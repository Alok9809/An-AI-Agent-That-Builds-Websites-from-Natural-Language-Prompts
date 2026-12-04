import asyncio
import json
import logging
import re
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
    _repair_missing_react_hook_imports,
    validate_project_files,
)
from app.services.debugging_loop import run_autonomous_debug_loop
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
    if theme_mode != "dark" or not code:
        return code

    pal = spec.get("color_palette") or {}
    card = pal.get("card", "#13221D")
    surface = pal.get("surface", "#0D1714")
    border = pal.get("border", "#1F352E")
    text = pal.get("text", "#F1F5F9")
    muted = pal.get("muted", "#94A3B8")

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
        retries = min(2, max(1, int(getattr(settings, "AI_MAX_RETRIES", 1))))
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
                    cleaned = re.sub(r"\b(store\.records\.[A-Za-z0-9_$]+)\[0\]\.", r"\1?.[0]?.", cleaned)
                    cleaned = re.sub(r"\b(store\.records\[[^\]]+\])\[0\]\.", r"\1?.[0]?.", cleaned)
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
        run_live_build: bool = False,
        install_deps: bool = False,
    ) -> AsyncIterator[Dict[str, Any]]:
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
            theme_rule = (
                f"Theme MUST match app dark palette: bg={palette.get('background', '#080B14')}, card={palette.get('card', '#111A30')}, "
                f"border={palette.get('border', '#252B3A')}, text={palette.get('text', '#F5F5F7')}, primary={palette.get('primary', '#3867FF')}. "
                "NEVER use bg-white, bg-gray-50, bg-gray-100, bg-gray-200, or text-gray-900."
                if theme_mode == "dark"
                else f"Theme palette: bg={palette.get('background', '#F8FAFC')}, card={palette.get('card', '#FFFFFF')}, primary={palette.get('primary', '#2563EB')}."
            )

            shared_exports_ctx = {
                k: exports_registry[k]
                for k in ("src/data/seedData.js", "src/hooks/useAppStore.js", "src/components/DataTable.jsx", "src/components/EntityFormModal.jsx")
                if k in exports_registry
            }

            async def _build_page(fpath: str) -> Dict[str, Any]:
                async with sem:
                    comp_name = fpath.split("/")[-1].replace(".jsx", "")
                    planned_meta = planned_by_path.get(fpath, {})
                    page_prompt = (
                        f"Write src/pages/{comp_name}.jsx for {brand} ({spec.get('application_category')}).\n"
                        f"Prompt goal: {prompt[:240]}\n"
                        f"Page Purpose: {planned_meta.get('purpose', comp_name)}\n"
                        f"Related Entities & APIs: {json.dumps({'entities': planned_meta.get('related_entities', []), 'apis': planned_meta.get('related_apis', [])})}\n"
                        f"All Entities (USE exact `exactRecordKey` inside store.records[key]): {json.dumps(entities_brief)}\n"
                        f"Roles & RBAC permissions: {json.dumps(roles_brief)}\n"
                        f"Upstream Shared Exports: {json.dumps(shared_exports_ctx)}\n"
                        f"{theme_rule}\n"
                        "Props: { store } where store.records[exactRecordKey] is an ARRAY, plus store.hasPermission('create'|'read'|'update'|'delete'), store.activeRole, store.createRecord, store.updateRecord, store.deleteRecord.\n"
                        "UI Quality: Include real domain workflows, search/filter controls, validated modal/form actions, loading/empty/error states, KPI summary cards, and role gating via `store.hasPermission?.(...)`.\n"
                        "Safety: Guard ALL array/index reads (`const list = Array.isArray(store.records?.[key]) ? store.records[key] : [];`). Never stub actions with alert().\n"
                        f"Start with `import React, {{ useState }} from 'react';`, export default function {comp_name}({{ store }}). "
                        "Only import from 'react' or 'lucide-react'. Output ONLY valid JSX code."
                    )
                    res = await self._generate_validated_file(
                        fpath=fpath,
                        file_prompt=page_prompt,
                        system_prompt=f"Output ONLY valid React JSX code for a {theme_mode}-themed Vite page component. No markdown fences.",
                        current_files=generated_files,
                        spec=spec,
                        plan=plan,
                        is_page_jsx=True,
                    )
                    return {"fpath": fpath, **res}

            fatal_disconnect = False
            consecutive_failures = 0
            page_results = await asyncio.gather(*[_build_page(fp) for fp in page_files]) if page_files else []
            for idx, res in enumerate(page_results, start=1):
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
                        "progress": self._calc_progress(tasks, idx / max(1, len(page_files))),
                        "current_file": fp,
                        "completed_files": completed_files[-15:],
                        "retry_count": total_retries,
                        "message": f"[FrontendAgent] ({idx}/{len(page_files)}) {res['status']}: {fp}",
                        "file": {"path": fp, "size": len(res["content"]), "status": res["status"]},
                    }
                elif res.get("fatal"):
                    file_statuses[fp] = "FAILED"
                    failed_files.append({"file": fp, "error": res.get("error") or "Connection lost"})
                    fatal_disconnect = True
                    break
                else:
                    consecutive_failures += 1
                    file_statuses[fp] = "BASELINE_GENERATED"
                    ai_fallback_files.append(fp)
                    completed_files.append(fp)
                    yield {
                        "stage": "frontend_generation",
                        "agent": "frontend",
                        "progress": self._calc_progress(tasks, idx / max(1, len(page_files))),
                        "current_file": fp,
                        "retry_count": total_retries,
                        "message": f"[FrontendAgent] ({idx}/{len(page_files)}) Kept BASELINE_GENERATED for {fp} ({(res.get('error') or '')[:90]})",
                        "file": {"path": fp, "size": len(generated_files[fp]), "status": "BASELINE_GENERATED"},
                    }

            _snapshot(4, "completed" if not fatal_disconnect else "failed")

            # Stage 6: BackendAgent — Genuine AI Backend Code Synthesis in Topological Dependency Order
            backend_all_paths = [
                p for p in (plan.get("topological_order") or sorted(generated_files.keys()))
                if p in generated_files and p.startswith("backend/")
            ]
            if plan.get("include_backend") and backend_all_paths and not fatal_disconnect:
                backend_code_paths = [
                    p for p in backend_all_paths
                    if p.endswith((".py", ".js"))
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
                    if not enable_backend_llm or bpath not in backend_code_paths:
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

                    planned_meta = planned_by_path.get(bpath, {})
                    dep_paths = planned_meta.get("depends_on") or []
                    upstream_ctx = {
                        dp: {
                            "exports": exports_registry.get(dp, {}),
                            "snippet": generated_files[dp][:1200],
                        }
                        for dp in dep_paths
                        if dp in generated_files and not dp.endswith((".txt", ".json", ".example"))
                    }
                    b_prompt = (
                        f"Write complete production code for `{bpath}`.\n"
                        f"Application: {brand} ({spec.get('application_category')})\n"
                        f"User Prompt: {prompt[:260]}\n"
                        f"Stack: {plan.get('backend_stack')} | Database: {plan.get('database_type')}\n"
                        f"File Role: {planned_meta.get('purpose', bpath)}\n"
                        f"Required Exports: {json.dumps(planned_meta.get('exports', []))}\n"
                        f"API Contracts: {json.dumps((spec.get('api_requirements') or [])[:16])}\n"
                        f"Entities: {json.dumps(entities_brief)}\n"
                        f"Roles & Permissions: {json.dumps(roles_brief)}\n"
                        f"Upstream Backend Dependencies: {json.dumps(upstream_ctx, indent=2)[:2800]}\n\n"
                        "Requirements:\n"
                        "- Implement real validation, RBAC role enforcement, error handling, CRUD/business logic, and `/health` check.\n"
                        "- For `backend/server.js`, export `export function createApp()` returning the Express `app` (and `export default app`) cleanly.\n"
                        "- For `backend/tests/*`, import ONLY exact exported symbols present in upstream dependencies.\n"
                        "- Match upstream dependency export names cleanly and never expose credentials.\n"
                        "Output ONLY raw complete file source code with zero markdown fences."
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
            if "/health" not in backend_entry and self.provider.is_llm and getattr(settings, "AI_ENABLE_INTEGRATION_AGENT", True):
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

        # Stage 8 & 9: TestingAgent -> DebuggingAgent Multi-Level Validation Loop
        yield {
            "stage": "validation",
            "agent": "testing",
            "progress": self._calc_progress(tasks, 0.2),
            "message": "[TestingAgent] Running Level 1 (structure/manifest) & Level 2 (syntax/imports/exports) checks...",
            "tasks": _snapshot(7, "in_progress"),
            "validation_status": "running",
        }

        if run_live_build:
            yield {
                "stage": "testing",
                "agent": "testing",
                "progress": self._calc_progress(tasks, 0.5),
                "message": "[TestingAgent] Running Level 3 (live build) & Level 4/5 (functional/runtime) sandbox verification...",
                "tasks": [t.model_dump() for t in tasks],
                "build_status": "running",
            }

        debug_events: List[Dict[str, Any]] = []

        async def _capture_dbg(evt: Dict[str, Any]):
            debug_events.append(evt)

        debug_res = await run_autonomous_debug_loop(
            project_id=project_id,
            files=generated_files,
            provider=self.provider,
            plan=plan,
            spec=spec,
            file_statuses=file_statuses,
            run_live_build=run_live_build,
            install_deps=install_deps,
            on_event=_capture_dbg,
        )

        for devt in debug_events:
            total_retries += 1
            yield {
                "stage": "debugging",
                "agent": "debugging",
                "progress": self._calc_progress(tasks),
                "retry_count": total_retries,
                "message": devt.get("message", "[DebuggingAgent] Applying targeted fix..."),
                "tasks": _snapshot(8, "in_progress"),
            }

        project_files = debug_res["files"]
        file_statuses = debug_res.get("file_statuses") or file_statuses
        validation = debug_res["validation"]
        if not debug_res["success"]:
            _snapshot(7, "failed")
            _snapshot(8, "failed")
            err_summary = "; ".join(f"{e.get('file')}: {e.get('error')}" for e in (validation.get("errors") or [])[:4])
            yield {
                "stage": "error",
                "agent": "debugging",
                "progress": self._calc_progress(tasks),
                "validation_status": "failed",
                "build_status": "failed" if run_live_build else "skipped",
                "failed_files": [{"file": e.get("file", ""), "error": e.get("error", "")} for e in (validation.get("errors") or [])],
                "file_statuses": file_statuses,
                "message": f"Validation/Build failed after autonomous repair: {err_summary}",
                "data": {"validation": validation, "build": debug_res.get("build"), "file_statuses": file_statuses, "tasks": [t.model_dump() for t in tasks]},
            }
            return

        _snapshot(7, "completed")
        _snapshot(8, "completed" if debug_events else "skipped")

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
            "build_status": "passed" if (debug_res.get("build") or {}).get("ok") else ("skipped" if not run_live_build else "failed"),
            "file_statuses": file_statuses,
            "generation_summary": generation_summary,
            "message": f"[Workspace] Persisted {len(project_files)} validated files to workspace '{project_id}'{fallback_notice}.",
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
