import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.services.ai_provider import BaseAIProvider, LocalOllamaProvider, get_ai_provider, strip_code_fences
from app.services.code_generator import _build_backend_scaffolding, _build_purpose_driven_fallback_page, _pascal_case
from app.services.code_validator import repair_project_files_async, validate_project_files
from app.services.project_memory import (
    analyze_change_impact,
    build_project_context,
    build_project_index,
    load_project_context,
    record_error_and_fix,
    record_modification,
    save_project_context,
    select_token_budget_context,
)
from app.services.workspace_manager import workspace_manager

logger = logging.getLogger("forma.modification_engine")

IMPACT_ANALYSIS_PROMPT = """You are a Senior Full-Stack Architect analyzing a change request on an existing FORMA application.
Given the project manifest, specification summary, and modification instruction, return JSON listing EVERY file that must be read or created so that components, routes, state, and backend APIs remain connected:
{
  "affected_existing_files": ["src/App.jsx", "src/data/seedData.js"],
  "files_to_create": ["src/pages/NewModulePage.jsx"],
  "rationale": "Brief impact explanation"
}
Return ONLY valid JSON."""

MODIFICATION_SYSTEM_PROMPT = """You are a Senior Full-Stack Architect inside FORMA modifying an existing React + Vite + FastAPI project.
Understand the full context of the existing files and apply ONLY the changes requested by the user while preserving all unrelated working features.

Return a single valid JSON object:
{
  "summary": "Brief description of what changed",
  "modified_files": {
    "src/path/to/File.jsx": "COMPLETE updated source code for that file"
  },
  "deleted_files": []
}

Rules:
1. Include EVERY file needed to keep imports, routes, state, and backend endpoints synchronized (e.g., if creating a new page, update `src/App.jsx` and `src/data/seedData.js`; if adding an entity/model, update `backend/models.py` and `backend/routes.py` as well).
2. Preserve `import React ... from 'react';` in JSX files and use ONLY supported packages (`react`, `lucide-react`, `clsx`, `tailwind-merge`) plus relative imports.
3. Never stub features with `alert()`.
4. Return ONLY valid JSON with no markdown fences."""


def _select_relevant_files(
    files: Dict[str, str],
    instruction: str,
    impacted_paths: Optional[List[str]] = None,
    max_chars: int = 28000,
) -> Dict[str, str]:
    """Selects impacted and core architectural files within character budget."""
    ins = instruction.lower()
    priority_paths = {
        "src/App.jsx",
        "src/data/seedData.js",
        "src/index.css",
        "src/components/AppShell.jsx",
        "src/hooks/useAppStore.js",
        "package.json",
    }
    impacted_set = set(impacted_paths or [])
    scored: List[Tuple[int, str]] = []
    for path in files:
        if path == "README.md":
            continue
        score = 0
        if path in impacted_set:
            score += 40
        if path in priority_paths:
            score += 15
        stem = path.split("/")[-1].lower().replace(".jsx", "").replace(".js", "").replace("page", "")
        if stem and stem in ins:
            score += 20
        if any(k in ins for k in ["backend", "api", "model", "database", "auth"]) and path.startswith("backend/"):
            score += 20
        scored.append((score, path))

    scored.sort(key=lambda x: (-x[0], x[1]))
    selected: Dict[str, str] = {}
    used = 0
    for _, path in scored:
        content = files[path]
        if used + len(content) > max_chars and len(selected) >= 4:
            continue
        selected[path] = content
        used += len(content)
    return selected


def _apply_structural_modification(
    files: Dict[str, str],
    instruction: str,
    spec: Optional[Dict[str, Any]] = None,
    selected_element: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, str], List[str], str]:
    """
    Offline fallback modifier used ONLY when no external LLM is configured or LLM fails.
    Updates CSS theme tokens, wires new generic purpose-driven pages into App.jsx & seedData.js,
    and updates backend models when requested.
    """
    ins = instruction.lower()
    updated = dict(files)
    modified_paths: List[str] = []
    actions_taken: List[str] = []

    # 1. Theme / Palette / Dark Mode Toggle updates
    if any(k in ins for k in ["theme", "dark mode", "light mode", "emerald", "purple", "amber", "blue", "color", "toggle"]):
        palette_patch: Dict[str, str] = {}
        if "emerald" in ins or "green" in ins:
            palette_patch["primary"], palette_patch["secondary"] = "#10B981", "#059669"
        elif "purple" in ins or "violet" in ins:
            palette_patch["primary"], palette_patch["secondary"] = "#8B5CF6", "#EC4899"
        elif "amber" in ins or "gold" in ins:
            palette_patch["primary"], palette_patch["secondary"] = "#F59E0B", "#EA580C"
        elif "blue" in ins or "cyan" in ins:
            palette_patch["primary"], palette_patch["secondary"] = "#06B6D4", "#3867FF"

        if "light" in ins and "dark mode toggle" not in ins:
            palette_patch.update({"background": "#F8FAFC", "surface": "#FFFFFF", "card": "#FFFFFF", "text": "#0F172A", "border": "#E2E8F0"})

        if palette_patch and "src/index.css" in updated:
            css = updated["src/index.css"]
            for var_key, css_name in [("primary", "--forma-primary"), ("secondary", "--forma-secondary"), ("background", "--forma-bg"), ("surface", "--forma-surface"), ("card", "--forma-card"), ("text", "--forma-text"), ("border", "--forma-border")]:
                if var_key in palette_patch:
                    css = re.sub(rf"({css_name}:\s*)[^;]+;", rf"\g<1>{palette_patch[var_key]};", css)
            updated["src/index.css"] = css
            modified_paths.append("src/index.css")
            actions_taken.append(f"Updated theme tokens ({', '.join(palette_patch.keys())})")

        if palette_patch and "src/data/seedData.js" in updated:
            sd = updated["src/data/seedData.js"]
            for k, v in palette_patch.items():
                sd = re.sub(rf'("{k}":\s*")[^"]+(")', rf'\g<1>{v}\g<2>', sd)
            updated["src/data/seedData.js"] = sd
            if "src/data/seedData.js" not in modified_paths:
                modified_paths.append("src/data/seedData.js")

        if ("dark mode" in ins or "toggle" in ins) and "src/App.jsx" in updated:
            app_code = updated["src/App.jsx"]
            if "isDark" not in app_code and "darkMode" not in app_code:
                app_code = app_code.replace(
                    "export default function App() {",
                    "export default function App() {\n"
                    "  const [isDark, setIsDark] = React.useState(() => {\n"
                    "    try { return window.localStorage.getItem('forma_theme') !== 'light'; } catch { return true; }\n"
                    "  });\n"
                    "  React.useEffect(() => {\n"
                    "    document.documentElement.classList.toggle('dark', isDark);\n"
                    "    try { window.localStorage.setItem('forma_theme', isDark ? 'dark' : 'light'); } catch {}\n"
                    "  }, [isDark]);",
                    1,
                )
                updated["src/App.jsx"] = app_code
                if "src/App.jsx" not in modified_paths:
                    modified_paths.append("src/App.jsx")
                actions_taken.append("Added persisted dark mode toggle state in App.jsx")

    # 2. Add a New Page / Module dynamically from instruction
    add_page_match = re.search(
        r"(?:add|create|include|build)\s+(?:a|an|new)?\s*([a-zA-Z0-9\s-]{2,28}?)\s*(?:module|page|section|tab|tracker|dashboard)(?:\s|$|\.)",
        instruction,
        re.IGNORECASE,
    )
    if add_page_match or ("pricing" in ins and ("add" in ins or "create" in ins)):
        raw_mod = add_page_match.group(1).strip() if add_page_match else "Pricing"
        mod_name = " ".join(w.capitalize() for w in raw_mod.split()[:3]) or "Custom Module"
        route = "/" + re.sub(r"[^a-z0-9]+", "-", mod_name.lower()).strip("-")
        comp_name = f"{_pascal_case(mod_name)}Page"
        page_path = f"src/pages/{comp_name}.jsx"
        page_spec = {
            "name": mod_name,
            "route": route,
            "purpose": f"Workspace for {mod_name.lower()} ({instruction.strip()})",
            "entities_used": [],
            "interactive_actions": [f"Create {mod_name}", "Filter", "Export CSV"],
        }
        updated[page_path] = _build_purpose_driven_fallback_page(page_spec, spec or {"entities": [], "color_palette": {}})
        modified_paths.append(page_path)

        if "src/App.jsx" in updated:
            app_code = updated["src/App.jsx"]
            import_line = f"import {comp_name} from './pages/{comp_name}.jsx';"
            if import_line not in app_code:
                app_code = app_code.replace("export default function App()", f"{import_line}\n\nexport default function App()", 1)
            route_case = f"    if (activeRoute === '{route}') return <{comp_name} store={{store}} />;"
            if route_case not in app_code and "const { activeRoute } = store;" in app_code:
                app_code = app_code.replace("const { activeRoute } = store;", f"const {{ activeRoute }} = store;\n{route_case}", 1)
            updated["src/App.jsx"] = app_code
            if "src/App.jsx" not in modified_paths:
                modified_paths.append("src/App.jsx")

        if "src/data/seedData.js" in updated and f'"route": "{route}"' not in updated["src/data/seedData.js"]:
            sd = updated["src/data/seedData.js"]
            new_page_json = json.dumps({"name": mod_name, "route": route, "purpose": page_spec["purpose"], "icon": "Layers"}, indent=6)
            sd = re.sub(r'("pages":\s*\[)', rf'\g<1>\n    {new_page_json},', sd, count=1)
            updated["src/data/seedData.js"] = sd
            if "src/data/seedData.js" not in modified_paths:
                modified_paths.append("src/data/seedData.js")

        actions_taken.append(f"Created & wired {page_path} at route {route}")

    # 3. Add Database Model / Backend Endpoint
    if any(k in ins for k in ["database model", "backend", "api endpoint", "schema", "model"]):
        model_match = re.search(r"(?:model|table|collection|endpoint)\s+(?:for\s+|named\s+)?([A-Za-z0-9_]+)", instruction, re.IGNORECASE)
        model_name = _pascal_case(model_match.group(1)) if model_match else "AuditLog"
        if "backend/models.py" in updated and f"class {model_name}" not in updated["backend/models.py"]:
            updated["backend/models.py"] += f"\n\nclass {model_name}Create(BaseModel):\n    title: str\n    status: str = 'Active'\n"
            modified_paths.append("backend/models.py")
        elif "backend/main.py" not in updated and spec:
            backend_files = _build_backend_scaffolding(spec)
            updated.update(backend_files)
            modified_paths.extend(backend_files.keys())
        actions_taken.append(f"Updated backend schema ({model_name})")

    # 4. Selected element text replacement
    if not modified_paths and selected_element and selected_element.get("text"):
        target_text = selected_element["text"].strip()
        for p, content in list(updated.items()):
            if target_text in content:
                replacement = re.sub(r"^(change this to|make this)\s*", "", instruction, flags=re.IGNORECASE).strip(' "\'')
                if replacement:
                    updated[p] = content.replace(target_text, replacement, 1)
                    modified_paths.append(p)
                    actions_taken.append(f"Updated selected text in {p}")
                    break

    summary = "; ".join(actions_taken) if actions_taken else "No automated offline modification rule matched; configure an LLM key for arbitrary code changes."
    return updated, modified_paths, summary


async def modify_project_files_async(
    files: Dict[str, str],
    instruction: str,
    spec: Optional[Dict[str, Any]] = None,
    selected_element: Optional[Dict[str, Any]] = None,
    provider: Optional[BaseAIProvider] = None,
    project_id: Optional[str] = None,
) -> Tuple[Dict[str, str], List[str], str]:
    """
    Context-aware multi-file modification engine using structured project memory:
    1. Loads persisted ProjectContext (prior requirements, API contracts, known errors/fixes) if available.
    2. When LLM is configured: performs impact analysis -> reads affected files + wiring files
       -> requests targeted complete file updates -> validates entire project + auto-repairs.
       Raises RuntimeError if LLM edits remain invalid after repair (never silently corrupts).
    3. When offline: runs structural modifier and validates result.
    """
    active_provider = provider or get_ai_provider()
    proj_memory: Optional[Dict[str, Any]] = None
    if project_id:
        proj_root = workspace_manager.get_project_root(project_id, create=False)
        if proj_root.exists():
            proj_memory = load_project_context(proj_root)

    if active_provider.is_llm:
        manifest = sorted(files.keys())
        is_local = isinstance(active_provider, LocalOllamaProvider)
        det_impact = analyze_change_impact(files, instruction, spec=spec)
        impacted_paths: List[str] = list(det_impact.get("candidate_files") or [])

        if not is_local:
            try:
                impact_prompt = (
                    f"Modification Instruction: {instruction}\n"
                    f"Existing Files Manifest:\n{json.dumps(manifest)}\n"
                    f"Specification Summary: {json.dumps({'brand': (spec or {}).get('brand_name'), 'pages': [p.get('name') for p in (spec or {}).get('pages', [])], 'entities': [e.get('name') for e in (spec or {}).get('entities', [])]})}\n"
                )
                impact = await active_provider.generate_json(
                    prompt=impact_prompt,
                    system_prompt=IMPACT_ANALYSIS_PROMPT,
                    temperature=0.1,
                    max_retries=1,
                )
                impacted_paths = list(dict.fromkeys([*(impact.get("affected_existing_files") or []), *impacted_paths]))
            except Exception as exc:
                logger.debug("Impact analysis skipped, using heuristic file selection: %s", exc)

        relevant, ctx_summary = select_token_budget_context(
            files,
            instruction,
            impacted_paths=impacted_paths,
            max_chars=12000 if is_local else None,
        )
        proj_index = build_project_index(files, spec=spec)
        index_limit = 2000 if is_local else 4000
        memory_notes = ""
        if proj_memory:
            compact_mem = {
                "original_requirements": str(proj_memory.get("original_requirements", ""))[:240],
                "recent_modifications": (proj_memory.get("modifications") or [])[-3:],
                "known_errors": (proj_memory.get("known_errors") or [])[-3:],
                "api_contracts": (proj_memory.get("api_contracts") or [])[:8],
            }
            memory_notes = f"\nProject Memory:\n{json.dumps(compact_mem, indent=2)}\n"

        edit_prompt = (
            f"Modification Instruction: {instruction}\n"
            + (f"Selected UI Element Context: {json.dumps(selected_element)}\n" if selected_element else "")
            + memory_notes
            + f"\nProject Symbolic Index Summary:\n{json.dumps(proj_index['files'], indent=2)[:index_limit]}\n"
            + f"\nAll Project Files Manifest:\n{json.dumps(manifest)}\n"
            + f"\nRelevant File Contents ({ctx_summary['used_chars']} chars):\n{json.dumps(relevant, indent=2)}\n\n"
            + "Return JSON with `summary`, `modified_files` (or structured `operations`), and optional `deleted_files`."
        )
        result = await active_provider.generate_json(
            prompt=edit_prompt,
            system_prompt=MODIFICATION_SYSTEM_PROMPT,
            temperature=0.2,
            max_retries=1 if is_local else None,
        )
        mod_map = dict(result.get("modified_files") or {})
        deleted_list = list(result.get("deleted_files") or [])

        for op in result.get("operations") or []:
            op_type = op.get("operation")
            op_path = op.get("path")
            if op_type in {"create_file", "update_file"} and op_path and isinstance(op.get("content"), str):
                mod_map[op_path] = op["content"]
            elif op_type == "delete_file" and op_path:
                deleted_list.append(op_path)

        if not mod_map and not deleted_list:
            raise RuntimeError("AI modification did not produce any updated files.")

        from app.services.agent_orchestrator import sanitize_llm_page_theme

        candidate_files = dict(files)
        for del_path in deleted_list:
            candidate_files.pop(del_path, None)

        modified_paths: List[str] = []
        for path, content in mod_map.items():
            if isinstance(content, str) and content.strip():
                cleaned_content = strip_code_fences(content)
                if path.startswith("src/pages/") and spec:
                    cleaned_content = sanitize_llm_page_theme(cleaned_content, spec)
                candidate_files[path] = cleaned_content
                modified_paths.append(path)

        validation = validate_project_files(candidate_files)
        repair_notes: List[str] = []
        if not validation["valid"]:
            repaired, repair_notes = await repair_project_files_async(validation["files"], validation, active_provider)
            validation = validate_project_files(repaired)
            if not validation["valid"]:
                if project_id and proj_memory:
                    updated_mem = record_error_and_fix(proj_memory, validation["errors"])
                    save_project_context(workspace_manager.get_project_root(project_id, create=False), updated_mem)
                raise RuntimeError(f"Modified project failed validation: {validation['errors']}")

        summary_text = result.get("summary", "Applied LLM modifications")
        if project_id:
            root = workspace_manager.get_project_root(project_id, create=True)
            ctx = proj_memory or build_project_context(project_id, (spec or {}).get("description", ""), validation["files"], spec=spec)
            ctx["module_exports"] = build_project_index(validation["files"], spec=spec)["files"]
            ctx = record_modification(ctx, instruction, modified_paths, summary_text)
            if repair_notes:
                ctx = record_error_and_fix(ctx, [], repair_notes)
            save_project_context(root, ctx)

        return validation["files"], modified_paths, summary_text

    updated, modified_paths, summary = _apply_structural_modification(
        files=files, instruction=instruction, spec=spec, selected_element=selected_element
    )
    validation = validate_project_files(updated)
    if not validation["valid"]:
        raise RuntimeError(f"Fallback modification failed validation: {validation['errors']}")
    if project_id:
        root = workspace_manager.get_project_root(project_id, create=False)
        if root.exists():
            ctx = proj_memory or build_project_context(project_id, (spec or {}).get("description", ""), validation["files"], spec=spec)
            ctx = record_modification(ctx, instruction, modified_paths, summary)
            save_project_context(root, ctx)
    return validation["files"], modified_paths, summary
