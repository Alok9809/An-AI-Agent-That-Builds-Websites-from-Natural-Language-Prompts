import json
import logging
import re
from typing import Any, Callable, Coroutine, Dict, List, Optional

from app.core.config import settings
from app.services.ai_provider import BaseAIProvider, LocalOllamaProvider, get_ai_provider, strip_code_fences
from app.services.code_validator import (
    _find_missing_react_hooks,
    _repair_invalid_lucide_icons,
    _repair_missing_react_hook_imports,
    repair_project_files_async,
    sanitize_runtime_contracts,
    validate_project_files,
)
from app.services.sandbox_runner import sandbox_runner
from app.services.workspace_manager import workspace_manager

logger = logging.getLogger("forma.debugging_loop")

FILE_PATH_HINT_RE = re.compile(
    r"(src/[A-Za-z0-9_./-]+\.(?:jsx|js|tsx|ts|css)|backend/[A-Za-z0-9_./-]+\.(?:py|js|json)|package\.json|index\.html|vite\.config\.[jt]s)"
)


def identify_affected_files(errors: List[Dict[str, str]], files: Dict[str, str]) -> List[str]:
    """Maps static/Vite/Node/Python build tracebacks cleanly to project relative file paths."""
    found: List[str] = []
    for err in errors:
        f = str(err.get("file", "")).replace("\\", "/")
        if f in files and f not in found:
            found.append(f)
        msg = str(err.get("error", "")).replace("\\", "/")
        for match in FILE_PATH_HINT_RE.findall(msg):
            if match in files and match not in found:
                found.append(match)
        if "tests/health.test.js" in msg and "backend/tests/health.test.js" in files and "backend/tests/health.test.js" not in found:
            found.append("backend/tests/health.test.js")
    if not found and "src/App.jsx" in files:
        found.append("src/App.jsx")
    return found


async def run_autonomous_debug_loop(
    project_id: str,
    files: Dict[str, str],
    provider: Optional[BaseAIProvider] = None,
    plan: Optional[Dict[str, Any]] = None,
    spec: Optional[Dict[str, Any]] = None,
    file_statuses: Optional[Dict[str, str]] = None,
    run_live_build: bool = False,
    install_deps: bool = False,
    max_iterations: Optional[int] = None,
    on_event: Optional[Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]] = None,
) -> Dict[str, Any]:
    """
    Executes the multi-level execution-feedback autonomous debugging loop:
    - Level 1 & 2: Structural, manifest contract, syntax, import/export validation.
    - Level 3 (when run_live_build=True): Vite production build + Node/Python syntax & install checks.
    - Level 4 & 5 (when run_live_build=True): Functional API/runtime health checks via sandbox_runner.
    - On error: identifies responsible file & affected dependency contracts, runs targeted AI fix,
      marks modified files as AI_REPAIRED, re-syncs workspace, and re-validates.
    """
    active_provider = provider or get_ai_provider()
    is_local = isinstance(active_provider, LocalOllamaProvider)
    default_limit = 1 if is_local else settings.MAX_REPAIR_ITERATIONS
    limit = default_limit if max_iterations is None else max_iterations
    current_files = dict(files)
    statuses = dict(file_statuses or {})
    history: List[Dict[str, Any]] = []
    plan_deps = (plan or {}).get("dependencies") or {}

    workspace_manager.sync_files(project_id, current_files)
    workspace_manager.create_git_checkpoint(project_id, "Pre-validation snapshot")

    for iteration in range(limit + 1):
        static_res = validate_project_files(current_files, plan=plan)
        current_files = static_res["files"]
        all_errors: List[Dict[str, str]] = list(static_res.get("errors") or [])
        build_res: Optional[Dict[str, Any]] = None
        runtime_res: Optional[Dict[str, Any]] = None

        if static_res["valid"] and run_live_build:
            if on_event:
                await on_event({
                    "stage": "testing",
                    "agent": "testing",
                    "message": f"[TestingAgent] Running live build, JSX syntax & runtime render check (pass {iteration + 1})...",
                })
            workspace_manager.sync_files(project_id, current_files)
            build_res = await sandbox_runner.run_build_validation(project_id, install_deps=install_deps)
            if not build_res.get("ok"):
                all_errors.extend(build_res.get("errors") or [])
            else:
                runtime_res = await sandbox_runner.run_functional_runtime_checks(project_id, spec=spec)
                if not runtime_res.get("ok"):
                    all_errors.extend(runtime_res.get("errors") or [])

        if not all_errors:
            workspace_manager.sync_files(project_id, current_files)
            workspace_manager.create_git_checkpoint(project_id, f"Validated clean (iter {iteration})")
            for p in current_files:
                if statuses.get(p) not in {"AI_GENERATED", "AI_REPAIRED"}:
                    continue
                if runtime_res and runtime_res.get("ok") and p.startswith("backend/"):
                    statuses[p] = "FUNCTIONALLY_TESTED"
                elif build_res and build_res.get("ok"):
                    statuses[p] = "BUILD_VERIFIED"
            return {
                "success": True,
                "iterations": iteration,
                "files": current_files,
                "file_statuses": statuses,
                "validation": static_res,
                "build": build_res,
                "runtime": runtime_res,
                "history": history,
            }

        if iteration >= limit:
            for e in all_errors:
                if e.get("file") in statuses:
                    statuses[e["file"]] = "FAILED"
            return {
                "success": False,
                "iterations": iteration,
                "files": current_files,
                "file_statuses": statuses,
                "validation": {"valid": False, "errors": all_errors, "warnings": static_res.get("warnings", [])},
                "build": build_res,
                "runtime": runtime_res,
                "history": history,
            }

        affected = identify_affected_files(all_errors, current_files)
        if on_event:
            await on_event({
                "stage": "debugging",
                "agent": "debugging",
                "message": f"Debugging iteration {iteration + 1}/{limit}: repairing {', '.join(affected[:3])}...",
                "errors": all_errors[:4],
                "retry_count": iteration + 1,
            })

        static_only_errs = [e for e in all_errors if static_res["errors"] and e in static_res["errors"]]
        repaired_files, notes = await repair_project_files_async(
            current_files,
            {"files": current_files, "errors": all_errors},
            provider=active_provider,
            allow_llm=bool(static_only_errs),
        )
        for p in current_files:
            if repaired_files.get(p) != current_files.get(p):
                statuses[p] = "AI_REPAIRED" if active_provider.is_llm else statuses.get(p, "BASELINE_GENERATED")

        post_static = validate_project_files(repaired_files, plan=plan)
        repaired_files = post_static["files"]
        had_build_or_runtime_errs = bool((build_res and not build_res.get("ok")) or (runtime_res and not runtime_res.get("ok")))

        if active_provider.is_llm and (not post_static["valid"] or had_build_or_runtime_errs):
            remaining_errors = list(post_static.get("errors") or [])
            if had_build_or_runtime_errs:
                remaining_errors.extend((build_res or {}).get("errors") or [])
                remaining_errors.extend((runtime_res or {}).get("errors") or [])
            targets_to_fix = identify_affected_files(remaining_errors or all_errors, repaired_files)
            ai_targets = [p for p in targets_to_fix if statuses.get(p) in {"AI_GENERATED", "AI_REPAIRED", "FAILED"}]
            if ai_targets:
                targets_to_fix = ai_targets
            from app.services.agent_orchestrator import sanitize_llm_page_theme

            repair_cap = 1 if is_local else 5
            for target_path in targets_to_fix[:repair_cap]:
                err_text = "\n".join(
                    e["error"]
                    for e in (remaining_errors or all_errors)
                    if str(e.get("file", "")).replace("\\", "/") == target_path or target_path in str(e.get("error", "")).replace("\\", "/")
                )
                if not err_text:
                    err_text = "\n".join(e["error"] for e in (remaining_errors or all_errors)[:4])
                dep_context = {
                    dep: current_files[dep][:1400]
                    for dep in (plan_deps.get(target_path) or [])[:3]
                    if dep in current_files
                }
                extra_rules = ""
                if target_path.startswith("backend/") and "backend/package.json" in repaired_files:
                    extra_rules = (
                        "\nImportant: backend/package.json sets \"type\": \"module\" (ESM ONLY). "
                        "Use ES `import ... from '...'` and `export ...` (NEVER `require()` or `module.exports`) and ONLY declared packages.\n"
                    )
                elif target_path.startswith("src/"):
                    extra_rules = (
                        "\nImportant: `store?.schemas` is an object map (not an array). "
                        "Use `store?.getSchema?.(entityKey) || store?.schemas?.[entityKey] || Object.values(store?.schemas || {})[0]`.\n"
                    )
                dbg_prompt = (
                    f"Build/Syntax/Runtime verification failed for `{target_path}`.\n"
                    f"Captured errors:\n{err_text[:2000]}\n"
                    f"{extra_rules}\n"
                    f"Related dependency snippets:\n{json.dumps(dep_context, indent=2)}\n\n"
                    f"Project files manifest:\n{json.dumps(sorted(repaired_files.keys()))}\n\n"
                    f"Current `{target_path}` content:\n```\n{repaired_files.get(target_path, '')}\n```\n\n"
                    "Fix the exact syntax/import/runtime error cleanly and return the COMPLETE updated source code with no markdown fences."
                )
                try:
                    fixed = await active_provider.generate(
                        prompt=dbg_prompt,
                        system_prompt="You are a Principal Debugging Engineer. Fix the exact syntax/build/runtime error and output complete valid source code only.",
                        temperature=0.1,
                    )
                    cleaned = strip_code_fences(fixed)
                    if cleaned.strip():
                        if target_path.startswith("src/") and target_path.endswith((".js", ".jsx", ".ts", ".tsx")):
                            if spec:
                                cleaned = sanitize_llm_page_theme(cleaned, spec)
                            cleaned, _ = _repair_invalid_lucide_icons(cleaned)
                            cleaned, _ = sanitize_runtime_contracts(cleaned)
                            missing_hooks = _find_missing_react_hooks(cleaned)
                            if missing_hooks:
                                cleaned = _repair_missing_react_hook_imports(cleaned, missing_hooks)
                        repaired_files[target_path] = cleaned
                        statuses[target_path] = "AI_REPAIRED"
                        notes.append(f"DebuggingAgent patched {target_path}")
                except Exception as exc:
                    statuses[target_path] = "FAILED"
                    notes.append(f"DebuggingAgent failed on {target_path}: {exc}")

        history.append({"iteration": iteration + 1, "errors": all_errors, "repairs": notes})
        current_files = repaired_files
        workspace_manager.sync_files(project_id, current_files)

    return {
        "success": False,
        "iterations": limit,
        "files": current_files,
        "file_statuses": statuses,
        "validation": {"valid": False, "errors": []},
        "history": history,
    }
