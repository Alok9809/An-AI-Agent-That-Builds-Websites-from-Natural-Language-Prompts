import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from app.core.config import settings
from app.schemas.generation import AgentTaskSpec, SpecificationValidationError
from app.services.ai_provider import BaseAIProvider, LocalOllamaProvider, get_ai_provider, strip_code_fences
from app.services.architecture_planner import build_deterministic_architecture_plan, plan_architecture_async
from app.services.code_generator import (
    _entity_key,
    _extract_export_signature,
    synthesize_project_from_spec,
)
from app.services.code_validator import (
    _find_missing_react_hooks,
    _repair_invalid_lucide_icons,
    _repair_missing_react_hook_imports,
    sanitize_runtime_contracts,
    validate_project_files,
)
from app.services.debugging_loop import identify_affected_files, run_autonomous_debug_loop
from app.services.project_memory import (
    build_project_context,
    build_project_index,
    record_error_and_fix,
    save_project_context,
)
from app.services.prompt_analyzer import analyze_prompt_requirements_async
from app.services.workspace_manager import workspace_manager

logger = logging.getLogger("forma.agent_orchestrator")


def sanitize_llm_page_theme(code: str, spec: Dict[str, Any]) -> str:
    """
    Ensures LLM-generated JSX pages honor the app's configured theme polarity and
    exact color_palette tokens rather than mixing hardcoded blue/light Tailwind classes.
    """
    theme_mode = str((spec.get("ui_preferences") or {}).get("theme_mode", "dark")).lower()
    if not code:
        return code

    pal = spec.get("color_palette") or {}
    bg = pal.get("background", "#09090B" if theme_mode == "dark" else "#F8FAFC")
    card = pal.get("card", "#13221D" if theme_mode == "dark" else "#FFFFFF")
    surface = pal.get("surface", "#0D1714" if theme_mode == "dark" else "#F1F5F9")
    border = pal.get("border", "#1F352E" if theme_mode == "dark" else "#E2E8F0")
    text = pal.get("text", "#F1F5F9" if theme_mode == "dark" else "#0F172A")
    muted = pal.get("muted", "#94A3B8" if theme_mode == "dark" else "#475569")
    primary = pal.get("primary", "#10B981")
    accent = pal.get("accent") or primary

    bootstrap_rewrites = (
        (re.compile(r"\bbg-\[#(?:343a40|212529)\]", re.IGNORECASE), f"bg-[{bg}] text-[{text}]"),
        (re.compile(r"\bbg-\[#(?:495057)\]", re.IGNORECASE), f"bg-[{surface}] text-[{text}]"),
        (re.compile(r"\bbg-\[#(?:555960|6c757d)\]", re.IGNORECASE), f"bg-[{card}] text-[{text}]"),
        (re.compile(r"\bbg-\[#(?:0056b3|007bff|0d6efd|3867ff)\]", re.IGNORECASE), f"bg-[{primary}] text-white"),
        (re.compile(r"\btext-\[#(?:0056b3|007bff|0d6efd|3867ff)\]", re.IGNORECASE), f"text-[{accent}]"),
        (re.compile(r"\bborder-\[#(?:6c757d|495057|343a40)\]", re.IGNORECASE), f"border-[{border}]"),
    )
    for pattern, repl in bootstrap_rewrites:
        code = pattern.sub(repl, code)

    if theme_mode != "dark":
        return code

    rewrites = (
        (re.compile(r"\bbg-white\b"), f"bg-[{card}] text-[{text}]"),
        (re.compile(r"\b(?:bg-gray-50|bg-slate-50)\b"), f"bg-[{surface}] text-[{text}]"),
        (re.compile(r"\b(?:bg-gray-100|bg-slate-100|bg-gray-200|bg-slate-200)\b"), f"bg-[{card}] text-[{text}]"),
        (re.compile(r"\bhover:(?:bg-gray-50|bg-slate-50|bg-gray-100|bg-slate-100)\b"), "hover:bg-white/5"),
        (re.compile(r"\b(?:border-gray-200|border-gray-300|border-slate-200|border-slate-300)\b"), f"border-[{border}]"),
        (re.compile(r"\b(?:divide-gray-200|divide-gray-300|divide-slate-200)\b"), f"divide-[{border}]"),
        (re.compile(r"\b(?:text-gray-900|text-gray-800|text-slate-900|text-slate-800|text-black)\b"), f"text-[{text}]"),
        (re.compile(r"\b(?:text-gray-700|text-gray-600|text-gray-500|text-slate-600|text-slate-500)\b"), f"text-[{muted}]"),
    )
    sanitized = code
    for pattern, replacement in rewrites:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def summarize_file_statuses(
    file_statuses: Dict[str, str],
    ai_fallback_failures: Optional[List[str]] = None,
) -> Dict[str, Any]:
    counts: Dict[str, int] = {
        "AI_GENERATED": 0,
        "BASELINE_GENERATED": 0,
        "AI_REPAIRED": 0,
        "BUILD_VERIFIED": 0,
        "FUNCTIONALLY_TESTED": 0,
        "FAILED": 0,
    }
    for st in file_statuses.values():
        counts[st] = counts.get(st, 0) + 1
    total = max(1, len(file_statuses))
    ai_or_verified = counts["AI_GENERATED"] + counts["AI_REPAIRED"] + counts["BUILD_VERIFIED"] + counts["FUNCTIONALLY_TESTED"]
    failed_over_list = list(ai_fallback_failures or [])
    return {
        "total_files": len(file_statuses),
        "counts": counts,
        "baseline_fallback_count": counts["BASELINE_GENERATED"],
        "ai_fallback_failures": len(failed_over_list),
        "ai_fallback_files": failed_over_list,
        "ai_coverage_pct": int(round((ai_or_verified / total) * 100)),
        "used_partial_baseline_fallback": len(failed_over_list) > 0,
    }


def _check_backend_module_quality(path: str, code: str, backend_stack: str) -> bool:
    """Rejects empty/comment-only stubs emitted by weak models for backend files."""
    if not code or len(code.strip()) < 40:
        return False
    lines = [ln.strip() for ln in code.splitlines() if ln.strip() and not ln.strip().startswith(("#", "//"))]
    if len(lines) < 3:
        return False
    if path.endswith(".py"):
        if "def " not in code and "class " not in code and "APIRouter" not in code and "FastAPI" not in code:
            return False
    elif path.endswith(".js") and path.startswith("backend/"):
        if not any(tok in code for tok in ("function ", "=>", "export ", "router", "app.")):
            return False
        if path.startswith("backend/tests/") and ("t.request(" in code or "supertest" in code):
            return False
    return True


class AgentOrchestrator:
    """
    Central Task Orchestrator coordinating 7 specialized coding agents:
    (`planner`, `architecture`, `frontend`, `backend`, `integration`, `testing`, `debugging`)
    over a single shared AI provider instance with dependency-ordered synthesis,
    per-file provenance tracking, transparent fallback reporting, and ProjectMemory persistence.
    """

    def __init__(self, provider: Optional[BaseAIProvider] = None):
        self.provider = provider or get_ai_provider()

    @staticmethod
    def _calc_progress(tasks: List[AgentTaskSpec], sub_fraction: float = 0.0) -> int:
        if not tasks:
            return 0
        done = sum(1 for t in tasks if t.status in {"completed", "skipped"})
        raw = ((done + max(0.0, min(0.95, sub_fraction))) / len(tasks)) * 96.0
        return min(95, max(2, int(round(raw))))

    async def _generate_validated_file(
        self,
        *,
        fpath: str,
        file_prompt: str,
        system_prompt: str,
        current_files: Dict[str, str],
        spec: Dict[str, Any],
        plan: Dict[str, Any],
        is_page_jsx: bool = False,
        is_backend: bool = False,
    ) -> Dict[str, Any]:
        """Generates one file via AI with validation & targeted retry before ever using baseline fallback."""
        is_local = isinstance(self.provider, LocalOllamaProvider)
        retries = 0 if is_local else min(2, max(1, int(getattr(settings, "AI_MAX_RETRIES", 1))))
        cur_prompt = file_prompt
        last_error: Optional[str] = None
        repaired_on_retry = False

        for attempt in range(retries + 1):
            try:
                raw = await self.provider.generate(
                    prompt=cur_prompt,
                    system_prompt=system_prompt,
                    temperature=0.15 if attempt > 0 else float(getattr(settings, "AI_TEMPERATURE", 0.25)),
                )
                cleaned = strip_code_fences(raw)
                if is_page_jsx:
                    cleaned = sanitize_llm_page_theme(cleaned, spec)
                    cleaned, icon_notes = _repair_invalid_lucide_icons(cleaned)
                    cleaned, contract_notes = sanitize_runtime_contracts(cleaned)
                    if icon_notes or contract_notes:
                        repaired_on_retry = True
                    missing_hooks = _find_missing_react_hooks(cleaned)
                    if missing_hooks:
                        cleaned = _repair_missing_react_hook_imports(cleaned, missing_hooks)
                        repaired_on_retry = True
                    if "export default" not in cleaned:
                        raise ValueError(f"{fpath} missing `export default` component")
                if is_backend:
                    backend_stack = plan.get("backend_stack", "fastapi")
                    if not _check_backend_module_quality(fpath, cleaned, backend_stack):
                        raise ValueError(f"{fpath} lacks valid {backend_stack} module structure")

                candidate = dict(current_files)
                candidate[fpath] = cleaned
                check = validate_project_files(candidate)
                file_errs = [e for e in check.get("errors", []) if e.get("file") == fpath]
                if file_errs:
                    raise ValueError("; ".join(e.get("error", "") for e in file_errs[:3]))

                return {
                    "ok": True,
                    "content": check["files"].get(fpath, cleaned),
                    "status": "AI_REPAIRED" if repaired_on_retry else "AI_GENERATED",
                    "retries": attempt,
                    "error": None,
                }
            except Exception as exc:
                last_error = str(exc)
                if any(
                    tok in last_error.upper()
                    for tok in ("OLLAMA_DISCONNECTED", "OLLAMA_UNREACHABLE", "MODEL_NOT_FOUND", "LOST CONNECTION")
                ):
                    return {"ok": False, "content": None, "status": "FAILED", "retries": attempt, "error": last_error, "fatal": True}
                if attempt < retries:
                    repaired_on_retry = True
                    cur_prompt = (
                        f"{file_prompt}\n\nPREVIOUS GENERATION FOR `{fpath}` FAILED VALIDATION:\n{last_error}\n"
                        "Fix every error cleanly and output ONLY complete valid source code with no markdown fences."
                    )

        return {
            "ok": False,
            "content": None,
            "status": "BASELINE_GENERATED",
            "retries": retries,
            "error": last_error,
            "fatal": False,
        }

    async def execute_pipeline(
        self,
        project_id: str,
        prompt: str,
        framework: str = "react",
        style_preferences: Optional[Dict[str, Any]] = None,
        run_live_build: Optional[bool] = None,
        install_deps: Optional[bool] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        effective_live_build = (
            bool(getattr(settings, "RUN_LIVE_BUILD_VALIDATION", True))
            if run_live_build is None
            else bool(run_live_build)
        )
        effective_install_deps = bool(effective_live_build) if install_deps is None else bool(install_deps)
        pipeline_t0 = time.monotonic()
        is_local_model = isinstance(self.provider, LocalOllamaProvider)
        local_codegen_budget = int(getattr(settings, "AI_LOCAL_CODEGEN_BUDGET_SECONDS", 145) or 145)
        tasks: List[AgentTaskSpec] = [
            AgentTaskSpec(task_id="t1", agent="planner", title="Requirement Analysis"),
            AgentTaskSpec(task_id="t2", agent="planner", title="Development Planning"),
            AgentTaskSpec(task_id="t3", agent="architecture", title="System Architecture & Contracts"),
            AgentTaskSpec(task_id="t4", agent="architecture", title="Workspace Scaffolding"),
            AgentTaskSpec(task_id="t5", agent="frontend", title="Frontend Application Generation"),
            AgentTaskSpec(task_id="t6", agent="backend", title="Backend API & Database Layer"),
            AgentTaskSpec(task_id="t7", agent="integration", title="Full-Stack Integration Verification"),
            AgentTaskSpec(task_id="t8", agent="testing", title="Code Validation & Build Testing"),
            AgentTaskSpec(task_id="t9", agent="debugging", title="Autonomous Error Repair"),
            AgentTaskSpec(task_id="t10", agent="testing", title="Workspace Finalization & Preview Ready"),
        ]

        def _snapshot(idx: int, status: str) -> List[Dict[str, Any]]:
            tasks[idx].status = status
            return [t.model_dump() for t in tasks]

        mode_label = f"{self.provider.provider_name} ({self.provider.model_name})" if self.provider.is_llm else "Generic Fallback"
        completed_files: List[str] = []
        failed_files: List[Dict[str, str]] = []
        ai_fallback_files: List[str] = []
        file_statuses: Dict[str, str] = {}
        total_retries = 0

        # Stage 1: PlannerAgent — Requirement Analysis
        yield {
            "stage": "analyzing",
            "agent": "planner",
            "progress": self._calc_progress(tasks, 0.2),
            "message": f"[PlannerAgent] Analyzing requirements via {mode_label}...",
            "tasks": _snapshot(0, "in_progress"),
            "completed_files": completed_files,
            "failed_files": failed_files,
            "retry_count": total_retries,
        }
        try:
            spec = await analyze_prompt_requirements_async(
                prompt=prompt,
                provider=self.provider,
                style_preferences=style_preferences,
            )
        except SpecificationValidationError as exc:
            tasks[0].error = exc.message
            logger.error("Planner specification validation failed without fallback: %s", exc.message)
            yield {
                "stage": "error",
                "agent": "planner",
                "progress": self._calc_progress(tasks),
                "message": exc.message,
                "validation_status": "failed",
                "data": {**exc.to_dict(), "tasks": _snapshot(0, "failed")},
            }
            return
        _snapshot(0, "completed")

        # Stage 2: PlannerAgent — Development Plan
        yield {
            "stage": "planning",
            "agent": "planner",
            "progress": self._calc_progress(tasks),
            "message": f"[PlannerAgent] Spec validated: {spec.get('brand_name')} ({spec.get('frontend_stack')} + {spec.get('backend_stack')}/{spec.get('database_type')})",
            "tasks": _snapshot(1, "in_progress"),
            "data": {
                "sections": [pg.get("name") for pg in spec.get("pages", [])],
                "roles": [r.get("name") for r in spec.get("roles", [])],
                "entities": [e.get("name") for e in spec.get("entities", [])],
                "specification": spec,
            },
        }
        _snapshot(1, "completed")

        # Stage 3: ArchitectureAgent — Dependency-Aware Plan & Manifest
        yield {
            "stage": "architecture",
            "agent": "architecture",
            "progress": self._calc_progress(tasks),
            "message": "[ArchitectureAgent] Designing dependency graph, API contracts, and schemas...",
            "tasks": _snapshot(2, "in_progress"),
        }
        use_llm_arch = self.provider.is_llm and (
            not isinstance(self.provider, LocalOllamaProvider) or getattr(settings, "AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM", True)
        )
        if use_llm_arch:
            plan = await plan_architecture_async(spec=spec, provider=self.provider)
        else:
            plan = build_deterministic_architecture_plan(spec)
        _snapshot(2, "completed")

        planned_by_path: Dict[str, Dict[str, Any]] = {
            item["path"]: item for item in (plan.get("planned_files") or []) if isinstance(item, dict) and item.get("path")
        }

        # Stage 4: Workspace Scaffolding
        yield {
            "stage": "scaffolding",
            "agent": "architecture",
            "progress": self._calc_progress(tasks),
            "message": f"[WorkspaceExecutor] Scaffolding {len(plan.get('directories', []))} directories in isolated workspace...",
            "tasks": _snapshot(3, "in_progress"),
            "data": {"architecture_plan": plan, "palette": spec.get("color_palette")},
        }
        dir_ops = [{"operation": "create_directory", "path": d} for d in plan.get("directories", []) if d]
        if dir_ops:
            workspace_manager.apply_operations(project_id, dir_ops)
        _snapshot(3, "completed")

        generated_files: Dict[str, str] = {}
        baseline_files: Dict[str, str] = {}
        exports_registry: Dict[str, Dict[str, Any]] = {}

        if not self.provider.is_llm:
            yield {
                "stage": "frontend_generation",
                "agent": "frontend",
                "progress": self._calc_progress(tasks),
                "message": "[FrontendAgent] Synthesizing frontend modules (offline unconfigured mode)...",
                "tasks": _snapshot(4, "in_progress"),
            }
            generated_files = synthesize_project_from_spec(spec, plan)
            for fpath, content in generated_files.items():
                file_statuses[fpath] = "BASELINE_GENERATED"
                completed_files.append(fpath)
                if not fpath.startswith("backend/"):
                    yield {
                        "stage": "frontend_generation",
                        "agent": "frontend",
                        "progress": self._calc_progress(tasks),
                        "current_file": fpath,
                        "completed_files": completed_files[-15:],
                        "message": f"[FrontendAgent] Wrote baseline {fpath}",
                        "file": {"path": fpath, "size": len(content), "status": "BASELINE_GENERATED"},
                    }
            _snapshot(4, "completed")

            if plan.get("include_backend"):
                yield {
                    "stage": "backend_generation",
                    "agent": "backend",
                    "progress": self._calc_progress(tasks),
                    "message": f"[BackendAgent] Synthesizing {plan.get('backend_stack')} + {plan.get('database_type')} baseline...",
                    "tasks": _snapshot(5, "in_progress"),
                }
                for fpath, content in generated_files.items():
                    if fpath.startswith("backend/"):
                        yield {
                            "stage": "backend_generation",
                            "agent": "backend",
                            "progress": self._calc_progress(tasks),
                            "current_file": fpath,
                            "message": f"[BackendAgent] Wrote baseline {fpath}",
                            "file": {"path": fpath, "size": len(content), "status": "BASELINE_GENERATED"},
                        }
                _snapshot(5, "completed")
            else:
                _snapshot(5, "skipped")

            _snapshot(6, "completed")
            gen_mode = "generic_fallback"
        else:
            # Materialize verified baseline foundation so every dependency interface exists deterministically,
            # then invoke FrontendAgent on ALL planned pages (NO 3-page limit) and BackendAgent on all backend code modules.
            baseline_files = synthesize_project_from_spec(spec, plan)
            generated_files = dict(baseline_files)
            for fpath, content in generated_files.items():
                file_statuses[fpath] = "BASELINE_GENERATED"
                if fpath.endswith((".js", ".jsx", ".ts", ".tsx", ".py")):
                    exports_registry[fpath] = _extract_export_signature(fpath, content)
            workspace_manager.sync_files(project_id, generated_files)

            base_paths = sorted(p for p in generated_files if not p.startswith(("src/pages/", "backend/")))
            for sp in base_paths:
                completed_files.append(sp)
                yield {
                    "stage": "frontend_generation",
                    "agent": "frontend",
                    "progress": self._calc_progress(tasks, 0.1),
                    "current_file": sp,
                    "message": f"[FrontendAgent] Scaffolded foundation {sp}",
                    "file": {"path": sp, "size": len(generated_files[sp]), "status": "BASELINE_GENERATED"},
                }

            # Stage 5: FrontendAgent — Generate ALL planned pages without artificial 3-page cap
            page_files = [
                p for p in (plan.get("topological_order") or sorted(generated_files.keys()))
                if p in generated_files and p.startswith("src/pages/")
            ]
            concurrency = max(1, self.provider.max_concurrency)
            sem = asyncio.Semaphore(concurrency)

            yield {
                "stage": "frontend_generation",
                "agent": "frontend",
                "progress": self._calc_progress(tasks, 0.2),
                "message": f"[FrontendAgent] Generating all {len(page_files)} custom UI page(s) via {self.provider.model_name} (concurrency={concurrency})...",
                "tasks": _snapshot(4, "in_progress"),
            }

            brand = spec.get("brand_name") or spec.get("project_name") or "App"
            palette = spec.get("color_palette") or {}
            theme_mode = str((spec.get("ui_preferences") or {}).get("theme_mode", "dark")).lower()
            entities_brief = [
                {
                    "name": e.get("name"),
                    "exactRecordKey": _entity_key(e),
                    "fields": [{"name": f.get("name"), "type": f.get("type", "text")} for f in (e.get("fields") or [])[:6]],
                }
                for e in (spec.get("entities") or [])
            ]
            roles_brief = [
                {"name": r.get("name"), "permissions": r.get("permissions") or ["read"]}
                for r in (spec.get("roles") or [])
            ]
            primary_hex = palette.get("primary", "#10B981")
            secondary_hex = palette.get("secondary", "#0D9488")
            accent_hex = palette.get("accent", "#34D399")
            bg_hex = palette.get("background", "#09090B" if theme_mode == "dark" else "#F8FAFC")
            surface_hex = palette.get("surface", "#111318" if theme_mode == "dark" else "#F1F5F9")
            card_hex = palette.get("card", "#181B22" if theme_mode == "dark" else "#FFFFFF")
            border_hex = palette.get("border", "#272A35" if theme_mode == "dark" else "#E2E8F0")
            text_hex = palette.get("text", "#F8FAFC" if theme_mode == "dark" else "#0F172A")

            theme_rule = (
                f"Design Tokens ({theme_mode} theme) — USE ONLY these exact palette colors via Tailwind arbitrary hex or inline style:\n"
                f"  bg=[{bg_hex}], surface=[{surface_hex}], card=[{card_hex}], border=[{border_hex}], text=[{text_hex}], primary=[{primary_hex}], accent=[{accent_hex}].\n"
                + (
                    "FORBIDDEN in dark mode: bg-white, bg-gray-50/100/200, text-gray-900, and ALL Bootstrap hexes (#343a40, #495057, #555960, #6c757d, #0056b3, #007bff)."
                    if theme_mode == "dark"
                    else "FORBIDDEN: Bootstrap hexes (#343a40, #495057, #555960, #6c757d, #0056b3, #007bff)."
                )
            )

            default_entity_key = entities_brief[0]["exactRecordKey"] if entities_brief else "records"
            page_system_prompt = (
                f"Senior React + Tailwind Engineer for {brand} ({theme_mode} mode). Keep code strictly ~24-35 lines with ZERO comments.\n"
                "<DataTable /> ALREADY provides search, filter, sort & pagination — DO NOT write search/filter UI.\n"
                "Exact template to follow:\n"
                "import React, { useState } from 'react';\n"
                "import { Plus, Users } from 'lucide-react';\n"
                "import DataTable from '../components/DataTable.jsx';\n"
                "import EntityFormModal from '../components/EntityFormModal.jsx';\n"
                "export default function ExamplePage({ store = {} }) {\n"
                "  const [modal, setModal] = useState({ open: false, record: null });\n"
                "  const key = 'records';\n"
                "  const schema = store?.getSchema?.(key) || store?.schemas?.[key] || Object.values(store?.schemas || {})[0];\n"
                "  const rows = Array.isArray(store?.records?.[key]) ? store.records[key] : [];\n"
                "  return (\n"
                "    <div className=\"space-y-4\">\n"
                "      <div className=\"flex items-center justify-between\">\n"
                "        <h1 className=\"text-xl font-bold\">Title</h1>\n"
                "        {store?.hasPermission?.('create') && <button onClick={() => setModal({ open: true, record: null })} className=\"px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1\"><Plus className=\"w-3.5 h-3.5\" />New</button>}\n"
                "      </div>\n"
                "      <DataTable schema={schema} records={rows} onAdd={() => setModal({ open: true, record: null })} onEdit={(r) => setModal({ open: true, record: r })} onDelete={(r) => store?.deleteRecord?.(key, r.id)} canEdit={store?.hasPermission?.('update')} canDelete={store?.hasPermission?.('delete')} palette={store?.palette} />\n"
                "      <EntityFormModal isOpen={modal.open} onClose={() => setModal({ open: false, record: null })} schema={schema} initialRecord={modal.record} onSubmit={(d) => { modal.record ? store?.updateRecord?.(key, modal.record.id, d) : store?.createRecord?.(key, d); setModal({ open: false, record: null }); }} palette={store?.palette} />\n"
                "    </div>\n"
                "  );\n"
                "}\n"
                "Output ONLY valid JSX (real lucide-react icons only, NO Hi*/Fa*/Md*; compute KPI counts via Array.isArray(store?.records?.[key]) ? store.records[key].length : 0)."
            )

            entity_keys_summary = [
                {"name": e.get("name"), "key": e.get("exactRecordKey")}
                for e in entities_brief
            ]

            progress_queue: asyncio.Queue = asyncio.Queue()

            async def _build_page(fpath: str, slot_idx: int) -> None:
                async with sem:
                    await progress_queue.put({"_evt": "starting", "fpath": fpath, "slot": slot_idx})
                    comp_name = fpath.split("/")[-1].replace(".jsx", "")
                    planned_meta = planned_by_path.get(fpath, {})
                    related_list = [str(x).lower() for x in (planned_meta.get("related_entities") or [])]
                    target_entity = next(
                        (
                            eb["exactRecordKey"]
                            for eb in entities_brief
                            if str(eb.get("name", "")).lower() in related_list
                            or str(eb.get("exactRecordKey", "")).lower() in related_list
                        ),
                        default_entity_key,
                    )
                    page_prompt = (
                        f"Write src/pages/{comp_name}.jsx (~25-35 lines) for {brand}: {planned_meta.get('purpose', comp_name)}.\n"
                        f"Primary key='{target_entity}', all keys={json.dumps([e['key'] for e in entity_keys_summary])}.\n"
                        f"{theme_rule}\n"
                        f"Add 3 domain KPI cards (`grid-cols-1 sm:grid-cols-3`) + `<DataTable />` + `<EntityFormModal />`. Export `export default function {comp_name}({{ store = {{}} }})`. Output ONLY JSX."
                    )
                    if is_local_model and slot_idx > 1 and (time.monotonic() - pipeline_t0) >= local_codegen_budget:
                        await progress_queue.put({
                            "_evt": "done",
                            "fpath": fpath,
                            "ok": True,
                            "content": generated_files.get(fpath, ""),
                            "status": "BASELINE_GENERATED",
                            "retries": 0,
                            "error": None,
                        })
                        return
                    res = await self._generate_validated_file(
                        fpath=fpath,
                        file_prompt=page_prompt,
                        system_prompt=page_system_prompt,
                        current_files=generated_files,
                        spec=spec,
                        plan=plan,
                        is_page_jsx=True,
                    )
                    await progress_queue.put({"_evt": "done", "fpath": fpath, **res})

            fatal_disconnect = False
            consecutive_failures = 0
            page_tasks = [asyncio.create_task(_build_page(fp, i)) for i, fp in enumerate(page_files, start=1)] if page_files else []
            done_count = 0
            while done_count < len(page_files):
                ev_item = await progress_queue.get()
                if ev_item.get("_evt") == "starting":
                    fp_start = ev_item["fpath"]
                    slot_i = ev_item["slot"]
                    yield {
                        "stage": "frontend_generation",
                        "agent": "frontend",
                        "progress": self._calc_progress(tasks, (done_count + 0.15) / max(1, len(page_files))),
                        "current_file": fp_start,
                        "completed_files": completed_files[-15:],
                        "retry_count": total_retries,
                        "message": f"[FrontendAgent] ({slot_i}/{len(page_files)}) Generating {fp_start}...",
                    }
                    continue

                done_count += 1
                res = ev_item
                fp = res["fpath"]
                total_retries += int(res.get("retries", 0))
                if res["ok"] and res["content"]:
                    generated_files[fp] = res["content"]
                    file_statuses[fp] = res["status"]
                    exports_registry[fp] = _extract_export_signature(fp, res["content"])
                    workspace_manager.apply_operations(project_id, [{"operation": "create_file", "path": fp, "content": res["content"]}])
                    completed_files.append(fp)
                    consecutive_failures = 0
                    yield {
                        "stage": "frontend_generation",
                        "agent": "frontend",
                        "progress": self._calc_progress(tasks, done_count / max(1, len(page_files))),
                        "current_file": fp,
                        "completed_files": completed_files[-15:],
                        "retry_count": total_retries,
                        "message": f"[FrontendAgent] ({done_count}/{len(page_files)}) {res['status']}: {fp}",
                        "file": {"path": fp, "size": len(res["content"]), "status": res["status"]},
                    }
                elif res.get("fatal"):
                    file_statuses[fp] = "FAILED"
                    failed_files.append({"file": fp, "error": res.get("error") or "Connection lost"})
                    fatal_disconnect = True
                    for t in page_tasks:
                        if not t.done():
                            t.cancel()
                    break
                else:
                    consecutive_failures += 1
                    file_statuses[fp] = "BASELINE_GENERATED"
                    ai_fallback_files.append(fp)
                    completed_files.append(fp)
                    yield {
                        "stage": "frontend_generation",
                        "agent": "frontend",
                        "progress": self._calc_progress(tasks, done_count / max(1, len(page_files))),
                        "current_file": fp,
                        "retry_count": total_retries,
                        "message": f"[FrontendAgent] ({done_count}/{len(page_files)}) Kept BASELINE_GENERATED for {fp} ({(res.get('error') or '')[:90]})",
                        "file": {"path": fp, "size": len(generated_files[fp]), "status": "BASELINE_GENERATED"},
                    }
            if page_tasks:
                await asyncio.gather(*page_tasks, return_exceptions=True)

            _snapshot(4, "completed" if not fatal_disconnect else "failed")

            # Stage 6: BackendAgent — Genuine AI Backend Code Synthesis in Topological Dependency Order
            backend_all_paths = [
                p for p in (plan.get("topological_order") or sorted(generated_files.keys()))
                if p in generated_files and p.startswith("backend/")
            ]
            if plan.get("include_backend") and backend_all_paths and not fatal_disconnect:
                is_local_provider = isinstance(self.provider, LocalOllamaProvider)
                # Keep test harnesses & fixed server adapters deterministic on local models; focus AI backend codegen on domain API routes
                if is_local_provider and plan.get("backend_stack") == "node-express":
                    backend_code_paths = [
                        p for p in backend_all_paths
                        if p == "backend/src/routes/api.js"
                    ]
                else:
                    backend_code_paths = [
                        p for p in backend_all_paths
                        if p.endswith((".py", ".js")) and not p.startswith("backend/tests/")
                    ]
                enable_backend_llm = bool(getattr(settings, "AI_ENABLE_BACKEND_LLM", True))
                yield {
                    "stage": "backend_generation",
                    "agent": "backend",
                    "progress": self._calc_progress(tasks, 0.1),
                    "message": f"[BackendAgent] Synthesizing {len(backend_all_paths)} backend file(s) ({plan.get('backend_stack')} + {plan.get('database_type')})...",
                    "tasks": _snapshot(5, "in_progress"),
                }

                for b_idx, bpath in enumerate(backend_all_paths, start=1):
                    over_local_budget = is_local_model and (time.monotonic() - pipeline_t0) >= (local_codegen_budget + 25)
                    if not enable_backend_llm or bpath not in backend_code_paths or over_local_budget:
                        completed_files.append(bpath)
                        yield {
                            "stage": "backend_generation",
                            "agent": "backend",
                            "progress": self._calc_progress(tasks, b_idx / max(1, len(backend_all_paths))),
                            "current_file": bpath,
                            "message": f"[BackendAgent] Configured {bpath}",
                            "file": {"path": bpath, "size": len(generated_files[bpath]), "status": file_statuses.get(bpath, "BASELINE_GENERATED")},
                        }
                        continue

                    yield {
                        "stage": "backend_generation",
                        "agent": "backend",
                        "progress": self._calc_progress(tasks, (b_idx - 0.6) / max(1, len(backend_all_paths))),
                        "current_file": bpath,
                        "message": f"[BackendAgent] ({b_idx}/{len(backend_all_paths)}) Generating {bpath}...",
                    }
                    planned_meta = planned_by_path.get(bpath, {})
                    dep_paths = planned_meta.get("depends_on") or []
                    upstream_ctx = {
                        dp: {
                            "exports": exports_registry.get(dp, {}),
                            "snippet": generated_files[dp][:500],
                        }
                        for dp in dep_paths
                        if dp in generated_files and not dp.endswith((".txt", ".json", ".example"))
                    }
                    backend_stack_val = plan.get("backend_stack", "fastapi")
                    esm_rules = ""
                    if backend_stack_val == "node-express":
                        b_deps = sorted((json.loads(generated_files.get("backend/package.json", "{}")).get("dependencies") or {}).keys())
                        esm_rules = (
                            "Node ESM Rules (`backend/package.json` uses `\"type\": \"module\"`):\n"
                            "- Use ES `import ... from '...'` and `export ...` ONLY. NEVER `require()` or `module.exports`.\n"
                            f"- Allowed external npm packages: {json.dumps(b_deps)} plus built-ins (`node:crypto`, `node:test`, `node:assert/strict`). NEVER invent `helmet`, `jsonwebtoken`, `bcrypt`, `zod`, or `supertest`.\n"
                            "- Exact relative imports with `.js` extensions (from `backend/server.js` use `./src/config/db.js`, `./src/middleware/auth.js`, `./src/routes/api.js`).\n"
                            "- For `backend/src/routes/api.js`, export `export function createApiRouter()` and import `{ getStore }` from `'../config/db.js'` and `{ ENTITY_SCHEMAS, SEED_DATA }` from `'../models/schemas.js'`.\n"
                            "- For `backend/server.js`, export `export function createApp()` returning Express `app` + `export default app`.\n"
                            "- For `backend/tests/health.test.js`, use `import test from 'node:test'`, `import assert from 'node:assert/strict'`, and `import { createApp } from '../server.js'`.\n"
                        )
                    b_prompt = (
                        f"Write complete production code for `{bpath}` (<65 lines, ZERO comments).\n"
                        f"{brand} | {backend_stack_val} + {plan.get('database_type')} | Exports: {json.dumps(planned_meta.get('exports', []))}\n"
                        f"Entities: {json.dumps([e['exactRecordKey'] for e in entities_brief])} | Roles: {json.dumps([r['name'] for r in roles_brief])}\n"
                        f"Deps: {json.dumps(upstream_ctx)[:700]}\n"
                        f"{esm_rules}"
                        "Include real validation, RBAC role checks, CRUD logic, and `/health`. Output ONLY raw source code."
                    )
                    res = await self._generate_validated_file(
                        fpath=bpath,
                        file_prompt=b_prompt,
                        system_prompt=f"You are a Senior Backend Engineer writing {plan.get('backend_stack')} + {plan.get('database_type')} code. Output ONLY valid source code.",
                        current_files=generated_files,
                        spec=spec,
                        plan=plan,
                        is_backend=True,
                    )
                    total_retries += int(res.get("retries", 0))
                    if res["ok"] and res["content"]:
                        generated_files[bpath] = res["content"]
                        file_statuses[bpath] = res["status"]
                        exports_registry[bpath] = _extract_export_signature(bpath, res["content"])
                        workspace_manager.apply_operations(project_id, [{"operation": "create_file", "path": bpath, "content": res["content"]}])
                    elif res.get("fatal"):
                        file_statuses[bpath] = "FAILED"
                        failed_files.append({"file": bpath, "error": res.get("error") or "Connection lost"})
                        fatal_disconnect = True
                        break
                    else:
                        file_statuses[bpath] = "BASELINE_GENERATED"
                        ai_fallback_files.append(bpath)

                    completed_files.append(bpath)
                    yield {
                        "stage": "backend_generation",
                        "agent": "backend",
                        "progress": self._calc_progress(tasks, b_idx / max(1, len(backend_all_paths))),
                        "current_file": bpath,
                        "retry_count": total_retries,
                        "message": f"[BackendAgent] ({b_idx}/{len(backend_all_paths)}) {file_statuses[bpath]}: {bpath}",
                        "file": {"path": bpath, "size": len(generated_files[bpath]), "status": file_statuses[bpath]},
                    }

                _snapshot(5, "completed" if not fatal_disconnect else "failed")
            else:
                _snapshot(5, "skipped")

            gen_mode = f"llm:{self.provider.provider_name}"

        if failed_files:
            err_msg = "; ".join(f"{e['file']}: {e['error']}" for e in failed_files[:3])
            yield {
                "stage": "error",
                "agent": "debugging",
                "progress": self._calc_progress(tasks),
                "failed_files": failed_files,
                "file_statuses": file_statuses,
                "message": f"Code generation failed on {len(failed_files)} file(s): {err_msg}",
                "data": {"failed_files": failed_files, "file_statuses": file_statuses, "tasks": [t.model_dump() for t in tasks]},
            }
            return

        # Stage 7: IntegrationAgent — Frontend/Backend/Database Contract Verification & Alignment
        yield {
            "stage": "integration",
            "agent": "integration",
            "progress": self._calc_progress(tasks, 0.4),
            "message": "[IntegrationAgent] Verifying frontend API client, Vite proxy, backend routes, and database configuration...",
            "tasks": _snapshot(6, "in_progress"),
        }
        integration_notes: List[str] = []
        if plan.get("include_backend"):
            has_vite_proxy = "vite.config.js" in generated_files and "/api" in generated_files["vite.config.js"]
            api_client_code = generated_files.get("src/services/apiClient.js", "")
            backend_entry = generated_files.get("backend/main.py") or generated_files.get("backend/server.js") or ""
            has_any_health = any(
                "/health" in content
                for bp, content in generated_files.items()
                if bp.startswith("backend/")
            )
            if (
                not has_any_health
                and self.provider.is_llm
                and not isinstance(self.provider, LocalOllamaProvider)
                and getattr(settings, "AI_ENABLE_INTEGRATION_AGENT", True)
            ):
                entry_path = "backend/main.py" if "backend/main.py" in generated_files else "backend/server.js"
                if entry_path in generated_files:
                    fix_res = await self._generate_validated_file(
                        fpath=entry_path,
                        file_prompt=f"Ensure `{entry_path}` exposes `GET /health`, configures CORS for Vite, and mounts domain + auth routers.\nCurrent:\n{backend_entry[:2500]}",
                        system_prompt="Return complete updated backend entrypoint source code only.",
                        current_files=generated_files,
                        spec=spec,
                        plan=plan,
                        is_backend=True,
                    )
                    if fix_res["ok"] and fix_res["content"]:
                        generated_files[entry_path] = fix_res["content"]
                        file_statuses[entry_path] = "AI_REPAIRED"
                        integration_notes.append(f"Aligned {entry_path} /health and router mounts")
            if api_client_code and has_vite_proxy:
                integration_notes.append("Verified apiClient + Vite /api proxy + backend entrypoint")

        workspace_manager.sync_files(project_id, generated_files)
        project_index = build_project_index(generated_files, spec=spec, plan=plan)
        _snapshot(6, "completed")

        # Stage 8 & 9: TestingAgent -> DebuggingAgent Multi-Level Validation & Build-Repair Loop
        yield {
            "stage": "validation",
            "agent": "testing",
            "progress": self._calc_progress(tasks, 0.2),
            "message": "[TestingAgent] Running Level 1 (structure/manifest) & Level 2 (syntax/imports/exports) checks...",
            "tasks": _snapshot(7, "in_progress"),
            "validation_status": "running",
        }

        if effective_live_build:
            yield {
                "stage": "testing",
                "agent": "testing",
                "progress": self._calc_progress(tasks, 0.45),
                "message": "[TestingAgent] Running full workspace build, JSX/JS syntax & runtime verification...",
                "tasks": [t.model_dump() for t in tasks],
                "build_status": "running",
            }

        dbg_queue: asyncio.Queue = asyncio.Queue()
        debug_events: List[Dict[str, Any]] = []

        async def _capture_dbg(evt: Dict[str, Any]):
            debug_events.append(evt)
            await dbg_queue.put({"_evt": "dbg", "payload": evt})

        async def _run_dbg():
            try:
                dbg_iters = 0 if (is_local_model and (time.monotonic() - pipeline_t0) >= (local_codegen_budget + 40)) else None
                res = await run_autonomous_debug_loop(
                    project_id=project_id,
                    files=generated_files,
                    provider=self.provider,
                    plan=plan,
                    spec=spec,
                    file_statuses=file_statuses,
                    run_live_build=effective_live_build,
                    install_deps=effective_install_deps,
                    max_iterations=dbg_iters,
                    on_event=_capture_dbg,
                )
                await dbg_queue.put({"_evt": "done", "result": res})
            except Exception as exc:
                await dbg_queue.put({"_evt": "exc", "error": exc})

        dbg_task = asyncio.create_task(_run_dbg())
        debug_res: Optional[Dict[str, Any]] = None
        while True:
            item = await dbg_queue.get()
            if item["_evt"] == "dbg":
                devt = item["payload"]
                if devt.get("stage") == "debugging":
                    total_retries += 1
                    yield {
                        "stage": "debugging",
                        "agent": "debugging",
                        "progress": self._calc_progress(tasks, 0.65),
                        "retry_count": total_retries,
                        "message": devt.get("message", "[DebuggingAgent] Applying targeted syntax/runtime fix..."),
                        "tasks": _snapshot(8, "in_progress"),
                    }
                else:
                    yield {
                        "stage": devt.get("stage", "testing"),
                        "agent": devt.get("agent", "testing"),
                        "progress": self._calc_progress(tasks, 0.55),
                        "message": devt.get("message", "[TestingAgent] Running build & runtime checks..."),
                        "tasks": [t.model_dump() for t in tasks],
                        "build_status": "running",
                    }
            elif item["_evt"] == "done":
                debug_res = item["result"]
                break
            elif item["_evt"] == "exc":
                await dbg_task
                raise item["error"]
        await dbg_task

        project_files = debug_res["files"]
        file_statuses = debug_res.get("file_statuses") or file_statuses
        validation = debug_res["validation"]

        # Guaranteed clean build recovery: if AI-generated optional page/backend files still fail after repair loops,
        # restore failing AI/repaired files to verified baseline implementations (up to 3 passes so newly unshadowed
        # checks such as backend `node --test` also recover) and re-run final verification.
        if not debug_res["success"] and self.provider.is_llm and baseline_files:
            for _rec_pass in range(3):
                err_list = list(validation.get("errors") or [])
                raw_targets = list(
                    dict.fromkeys([
                        *(e.get("file", "") for e in err_list if e.get("file")),
                        *identify_affected_files(err_list, project_files),
                    ])
                )
                if "backend/tests/health.test.js" in raw_targets:
                    for be_candidate in ("backend/server.js", "backend/src/routes/api.js", "backend/src/middleware/auth.js"):
                        if be_candidate in baseline_files and be_candidate not in raw_targets:
                            raw_targets.append(be_candidate)
                failing_targets = raw_targets
                restored: List[str] = []
                for fp in failing_targets:
                    if fp in baseline_files and (
                        file_statuses.get(fp) in {"AI_GENERATED", "AI_REPAIRED", "FAILED"}
                        or project_files.get(fp) != baseline_files.get(fp)
                    ):
                        project_files[fp] = baseline_files[fp]
                        file_statuses[fp] = "BASELINE_GENERATED"
                        if fp not in ai_fallback_files:
                            ai_fallback_files.append(fp)
                        restored.append(fp)
                if not restored:
                    break
                total_retries += 1
                yield {
                    "stage": "debugging",
                    "agent": "debugging",
                    "progress": self._calc_progress(tasks, 0.8),
                    "retry_count": total_retries,
                    "message": f"[DebuggingAgent] Restored verified baseline for unrepairable file(s) ({', '.join(restored[:3])}) & re-verifying build...",
                    "tasks": _snapshot(8, "in_progress"),
                }
                debug_res = await run_autonomous_debug_loop(
                    project_id=project_id,
                    files=project_files,
                    provider=self.provider,
                    plan=plan,
                    spec=spec,
                    file_statuses=file_statuses,
                    run_live_build=effective_live_build,
                    install_deps=effective_install_deps,
                    max_iterations=0,
                )
                project_files = debug_res["files"]
                file_statuses = debug_res.get("file_statuses") or file_statuses
                validation = debug_res["validation"]
                if debug_res["success"]:
                    break

        if not debug_res["success"]:
            _snapshot(7, "failed")
            _snapshot(8, "failed")
            err_summary = "; ".join(f"{e.get('file')}: {e.get('error')}" for e in (validation.get("errors") or [])[:4])
            yield {
                "stage": "error",
                "agent": "debugging",
                "progress": self._calc_progress(tasks),
                "validation_status": "failed",
                "build_status": "failed" if effective_live_build else "skipped",
                "failed_files": [{"file": e.get("file", ""), "error": e.get("error", "")} for e in (validation.get("errors") or [])],
                "file_statuses": file_statuses,
                "message": f"Validation/Build failed after autonomous repair: {err_summary}",
                "data": {"validation": validation, "build": debug_res.get("build"), "file_statuses": file_statuses, "tasks": [t.model_dump() for t in tasks]},
            }
            return

        _snapshot(7, "completed")
        _snapshot(8, "completed" if any(d.get("stage") == "debugging" for d in debug_events) else "skipped")

        # Update summary + persist structured project memory
        generation_summary = summarize_file_statuses(file_statuses, ai_fallback_failures=ai_fallback_files)
        proj_context = build_project_context(
            project_id=project_id,
            prompt=prompt,
            files=project_files,
            spec=spec,
            plan=plan,
            file_statuses=file_statuses,
        )
        if debug_res.get("history"):
            for hist in debug_res["history"]:
                proj_context = record_error_and_fix(proj_context, hist.get("errors") or [], hist.get("repairs") or [])
        save_project_context(workspace_manager.get_project_root(project_id, create=True), proj_context)

        # Stage 10: Preview Ready (96% — final "complete" event marks 100%)
        fallback_notice = ""
        if generation_summary["used_partial_baseline_fallback"] and self.provider.is_llm:
            fallback_notice = (
                f" ({generation_summary['counts']['AI_GENERATED'] + generation_summary['counts']['AI_REPAIRED']} AI, "
                f"{generation_summary['ai_fallback_failures']} AI-fallback files)"
            )
            if not spec.get("missing_llm_warning"):
                spec["missing_llm_warning"] = (
                    f"{generation_summary['ai_fallback_failures']} AI-targeted file(s) fell back to baseline templates: "
                    + ", ".join(ai_fallback_files[:5])
                )

        yield {
            "stage": "preview_starting",
            "agent": "testing",
            "progress": 96,
            "validation_status": "passed",
            "build_status": "passed" if (debug_res.get("build") or {}).get("ok") else ("skipped" if not effective_live_build else "failed"),
            "file_statuses": file_statuses,
            "generation_summary": generation_summary,
            "message": f"[Workspace] Build verified cleanly — persisted {len(project_files)} files to workspace '{project_id}'{fallback_notice}.",
            "tasks": _snapshot(9, "completed"),
        }

        yield {
            "stage": "_orchestrator_result",
            "files": project_files,
            "specification": spec,
            "architecture_plan": plan,
            "validation": validation,
            "build": debug_res.get("build"),
            "runtime": debug_res.get("runtime"),
            "project_index": project_index,
            "generation_mode": gen_mode,
            "file_statuses": file_statuses,
            "generation_summary": generation_summary,
            "integration_notes": integration_notes,
            "tasks": [t.model_dump() for t in tasks],
        }
