import json
import logging
import re
from typing import Any, Callable, Coroutine, Dict, List, Optional

from app.core.config import settings
from app.services.ai_provider import BaseAIProvider, get_ai_provider, strip_code_fences
from app.services.code_validator import repair_project_files_async, validate_project_files
from app.services.sandbox_runner import sandbox_runner
from app.services.workspace_manager import workspace_manager

logger = logging.getLogger("forma.debugging_loop")

FILE_PATH_HINT_RE = re.compile(r"(src/[A-Za-z0-9_./-]+\.(?:jsx|js|tsx|ts|css)|backend/[A-Za-z0-9_./-]+\.(?:py|js|json)|package\.json|index\.html)")


def identify_affected_files(errors: List[Dict[str, str]], files: Dict[str, str]) -> List[str]:
    """Maps static/Vite/Node/Python build tracebacks cleanly to project relative file paths."""
    found: List[str] = []
    for err in errors:
        f = err.get("file", "")
        if f in files and f not in found:
            found.append(f)
        msg = err.get("error", "")
        for match in FILE_PATH_HINT_RE.findall(msg):
            if match in files and match not in found:
                found.append(match)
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
    limit = settings.MAX_REPAIR_ITERATIONS if max_iterations is None else max_iterations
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

        repaired_files, notes = await repair_project_files_async(
            current_files,
            {"files": current_files, "errors": all_errors},
            provider=active_provider,
        )
        for p in current_files:
            if repaired_files.get(p) != current_files.get(p):
                statuses[p] = "AI_REPAIRED" if active_provider.is_llm else statuses.get(p, "BASELINE_GENERATED")

        if active_provider.is_llm and not notes:
            for target_path in affected[:3]:
                err_text = "\n".join(e["error"] for e in all_errors if e.get("file") == target_path or target_path in e.get("error", ""))
                if not err_text:
                    err_text = "\n".join(e["error"] for e in all_errors[:3])
                dep_context = {
                    dep: current_files[dep][:1400]
                    for dep in (plan_deps.get(target_path) or [])[:3]
                    if dep in current_files
                }
                dbg_prompt = (
                    f"Build/Validation failed for `{target_path}`.\n"
                    f"Captured errors:\n{err_text[:2000]}\n\n"
                    f"Related dependency snippets:\n{json.dumps(dep_context, indent=2)}\n\n"
                    f"Project files manifest:\n{json.dumps(sorted(repaired_files.keys()))}\n\n"
                    f"Current `{target_path}` content:\n```\n{repaired_files.get(target_path, '')}\n```\n\n"
                    "Fix ONLY the root cause error cleanly and return the COMPLETE updated source code with no markdown fences."
                )
                try:
                    fixed = await active_provider.generate(
                        prompt=dbg_prompt,
                        system_prompt="You are a Principal Debugging Engineer. Fix the exact build/runtime error and output complete valid source code only.",
                        temperature=0.1,
                    )
                    cleaned = strip_code_fences(fixed)
                    if cleaned.strip():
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
