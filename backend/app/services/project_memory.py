import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings

EXPORT_RE = re.compile(r"\bexport\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)")
PY_EXPORT_RE = re.compile(r"^(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
IMPORT_RE = re.compile(r"""^\s*import\s+[\s\S]*?\s+from\s+['"]([^'"]+)['"]""", re.MULTILINE)

IGNORED_MEMORY_PATHS = {
    "README.md",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "start.sh",
    "start.bat",
}


def _is_ignored_context_path(path: str) -> bool:
    norm = (path or "").replace("\\", "/").strip()
    if not norm or norm in IGNORED_MEMORY_PATHS:
        return True
    if norm.endswith(("package-lock.json", "yarn.lock", "pnpm-lock.yaml")):
        return True
    parts = norm.split("/")
    return any(p in {"node_modules", ".git", ".forma", "dist", "__pycache__", ".venv"} for p in parts)


def build_project_index(
    files: Dict[str, str],
    spec: Optional[Dict[str, Any]] = None,
    plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Constructs a lightweight symbolic index of all workspace files, exports,
    imports, and stack metadata so local and cloud models can inspect project
    structure within tight token budgets.
    """
    file_entries: Dict[str, Dict[str, Any]] = {}
    for path, content in sorted(files.items()):
        text = content or ""
        if path.endswith(".py"):
            exports = PY_EXPORT_RE.findall(text)
            has_default = False
        else:
            exports = EXPORT_RE.findall(text)
            has_default = bool(re.search(r"\bexport\s+default\b", text))
        imports = IMPORT_RE.findall(text)
        layer = "other"
        if path.startswith("src/pages/"):
            layer = "page"
        elif path.startswith("src/components/"):
            layer = "component"
        elif path.startswith("src/hooks/"):
            layer = "hook"
        elif path.startswith("src/services/"):
            layer = "service"
        elif path.startswith("src/data/"):
            layer = "data"
        elif path.startswith("backend/"):
            layer = "backend"
        elif path in {"package.json", "vite.config.js", "index.html", "src/App.jsx", "src/main.jsx", "src/index.css"}:
            layer = "core"

        file_entries[path] = {
            "layer": layer,
            "bytes": len(text.encode("utf-8")),
            "has_default": has_default,
            "exports": list(dict.fromkeys(exports))[:12],
            "imports": [imp for imp in imports if imp.startswith(".")][:12],
        }

    return {
        "brand": (spec or {}).get("brand_name") or (plan or {}).get("project_name") or "FORMA App",
        "frontend_stack": (spec or {}).get("frontend_stack") or (plan or {}).get("frontend_stack") or "react-vite",
        "backend_stack": (spec or {}).get("backend_stack") or (plan or {}).get("backend_stack") or "fastapi",
        "database_type": (spec or {}).get("database_type") or (plan or {}).get("database_type") or "mongodb",
        "file_count": len(file_entries),
        "manifest": list(file_entries.keys()),
        "files": file_entries,
    }


def analyze_change_impact(
    files: Dict[str, str],
    instruction: str,
    spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Determines impacted modules/layers cleanly before incremental editing."""
    ins = (instruction or "").lower()
    needs_backend = any(
        kw in ins
        for kw in ["api", "endpoint", "route", "database", "model", "schema", "module", "auth", "backend", "crud", "filter", "search"]
    )
    needs_dashboard_stats = any(
        kw in ins
        for kw in ["count", "counts", "total", "stat", "stats", "showing 0", "always 0", "metric", "kpi"]
    )
    needs_styles = any(kw in ins for kw in ["color", "theme", "sidebar", "dark", "light", "font", "css", "spacing", "layout", "padding"])
    needs_form_or_schema = any(
        kw in ins
        for kw in ["field", "feild", "fild", "modal", "form", "column", "coloumn", "input", "schema", "select", "dropdown", "textarea", "checkbox", "required"]
    )
    needs_auth_modal = any(
        kw in ins
        for kw in ["auth", "login", "sign in", "signin", "signup", "register", "password", "role switch"]
    )

    matched_files: List[str] = []
    if needs_dashboard_stats:
        for stat_path in ("src/pages/DashboardPage.jsx", "src/hooks/useAppStore.js"):
            if stat_path in files and stat_path not in matched_files:
                matched_files.append(stat_path)
    tokens = [t for t in re.split(r"[^a-z0-9]+", ins) if len(t) >= 3]
    for path in files:
        if _is_ignored_context_path(path):
            continue
        if path == "src/components/AuthModal.jsx" and not needs_auth_modal:
            continue
        lp = path.lower()
        if any(tok in lp for tok in tokens):
            matched_files.append(path)

    if needs_styles:
        for css_path in ("src/index.css", "src/components/AppShell.jsx", "styles.css", "index.html"):
            if css_path in files and css_path not in matched_files:
                matched_files.append(css_path)

    if needs_form_or_schema:
        for schema_path in (
            "src/data/seedData.js",
            "src/components/EntityFormModal.jsx",
            "src/components/DataTable.jsx",
            "backend/src/models/schemas.js",
            "backend/models.py",
        ):
            if schema_path in files and schema_path not in matched_files:
                matched_files.append(schema_path)

    if needs_backend:
        for be_path in (
            "backend/src/models/schemas.js",
            "backend/src/routes/api.js",
            "backend/server.js",
            "backend/models.py",
            "backend/routes.py",
            "backend/main.py",
            "src/data/seedData.js",
            "src/hooks/useAppStore.js",
            "src/App.jsx",
        ):
            if be_path in files and be_path not in matched_files:
                matched_files.append(be_path)

    return {
        "needs_backend": needs_backend,
        "needs_styles": needs_styles,
        "needs_form_or_schema": needs_form_or_schema,
        "candidate_files": matched_files,
        "spec_entities": [e.get("name") for e in (spec or {}).get("entities", [])],
    }


def select_token_budget_context(
    files: Dict[str, str],
    instruction: str,
    impacted_paths: Optional[List[str]] = None,
    max_chars: Optional[int] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """
    Token-aware context window manager:
    Selects only the most relevant existing files within `max_chars` plus a compact
    manifest summary of remaining files so small incremental edits stay fast and accurate.
    """
    budget = max_chars or settings.LOCAL_LLM_MAX_CONTEXT_CHARS
    impact = analyze_change_impact(files, instruction)
    ins_low = (instruction or "").lower()
    mentions_seed = any(
        tok in ins_low
        for tok in (
            "seed", "sample", "fixture", "nav", "menu", "page", "route", "schema",
            "pricing", "field", "feild", "fild", "modal", "form", "column", "coloumn",
            "input", "dropdown", "select", "textarea", "entity", "record",
        )
    )
    priority_order = list(dict.fromkeys([
        *(impacted_paths or []),
        *impact["candidate_files"],
        "src/data/seedData.js" if impact.get("needs_form_or_schema") else "src/App.jsx",
        "src/App.jsx",
        "src/components/AppShell.jsx",
        "src/index.css",
        "src/hooks/useAppStore.js",
        *([p for p in sorted(files.keys()) if p.startswith("src/pages/")][:2]),
        "src/data/seedData.js",
        "package.json",
    ]))

    scored: List[Tuple[int, str]] = []
    ins_tokens = set(re.split(r"[^a-z0-9]+", ins_low))
    for path in files:
        if _is_ignored_context_path(path):
            continue
        score = 0
        if path in priority_order:
            score += max(20, 100 - priority_order.index(path) * 5)
        if any(tok and len(tok) >= 3 and tok in path.lower() for tok in ins_tokens):
            if path == "src/components/AuthModal.jsx" and not any(
                k in ins_low for k in ("auth", "login", "sign in", "signin", "signup", "register", "password")
            ):
                score -= 25
            else:
                score += 45
        if path == "src/data/seedData.js" and len(files.get(path, "")) > max(6000, budget // 2) and not mentions_seed:
            score -= 60
        if score == 0:
            score = 5
        scored.append((score, path))

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected: Dict[str, str] = {}
    used = 0
    for _score, path in scored:
        content = files.get(path, "")
        cost = len(content) + len(path) + 32
        if used + cost > budget and selected:
            continue
        selected[path] = content
        used += cost

    summary = {
        "selected_paths": list(selected.keys()),
        "omitted_paths": [p for p in sorted(files.keys()) if p not in selected and not _is_ignored_context_path(p)],
        "used_chars": used,
        "max_chars": budget,
    }
    return selected, summary


def build_project_context(
    project_id: str,
    prompt: str,
    files: Dict[str, str],
    spec: Optional[Dict[str, Any]] = None,
    plan: Optional[Dict[str, Any]] = None,
    file_statuses: Optional[Dict[str, str]] = None,
    existing_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Builds structured project-level memory retaining specs, contracts, exports, errors, and modification history."""
    index = build_project_index(files, spec=spec, plan=plan)
    prev = existing_context or {}
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return {
        "project_id": project_id,
        "original_requirements": prev.get("original_requirements") or prompt,
        "updated_at": now,
        "specification": spec or prev.get("specification") or {},
        "architecture_manifest": {
            "topological_order": (plan or {}).get("topological_order") or prev.get("architecture_manifest", {}).get("topological_order", []),
            "planned_files": [
                {
                    "path": p.get("path"),
                    "layer": p.get("layer"),
                    "depends_on": p.get("depends_on", []),
                    "exports": p.get("exports", []),
                    "related_entities": p.get("related_entities", []),
                }
                for p in ((plan or {}).get("planned_files") or [])
                if isinstance(p, dict)
            ]
            or prev.get("architecture_manifest", {}).get("planned_files", []),
            "dependencies": (plan or {}).get("dependencies") or prev.get("architecture_manifest", {}).get("dependencies", {}),
        },
        "module_exports": {path: meta.get("exports", []) for path, meta in index["files"].items()},
        "api_contracts": (spec or {}).get("api_requirements") or prev.get("api_contracts", []),
        "database_schemas": (spec or {}).get("database_requirements") or prev.get("database_schemas", []),
        "file_statuses": file_statuses or prev.get("file_statuses", {}),
        "modifications": list(prev.get("modifications", [])),
        "known_errors": list(prev.get("known_errors", [])),
        "successful_fixes": list(prev.get("successful_fixes", [])),
    }


def record_modification(
    context: Dict[str, Any],
    instruction: str,
    modified_paths: List[str],
    summary: str,
) -> Dict[str, Any]:
    updated = dict(context)
    mods = list(updated.get("modifications") or [])
    mods.append({
        "timestamp": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "instruction": instruction[:240],
        "modified_paths": list(modified_paths),
        "summary": summary[:240],
    })
    updated["modifications"] = mods[-25:]
    updated["updated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return updated


def record_error_and_fix(
    context: Dict[str, Any],
    errors: List[Dict[str, str]],
    fixes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    updated = dict(context)
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    known = list(updated.get("known_errors") or [])
    for e in errors[:10]:
        known.append({"timestamp": now, "file": e.get("file", ""), "error": str(e.get("error", ""))[:260]})
    updated["known_errors"] = known[-30:]
    if fixes:
        sf = list(updated.get("successful_fixes") or [])
        for f in fixes:
            sf.append({"timestamp": now, "note": str(f)[:260]})
        updated["successful_fixes"] = sf[-30:]
    updated["updated_at"] = now
    return updated


def save_project_context(project_root: Path, context: Dict[str, Any]) -> None:
    try:
        meta_dir = project_root / ".forma"
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / "memory.json").write_text(json.dumps(context, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass


def load_project_context(project_root: Path) -> Optional[Dict[str, Any]]:
    try:
        p = project_root / ".forma" / "memory.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None
