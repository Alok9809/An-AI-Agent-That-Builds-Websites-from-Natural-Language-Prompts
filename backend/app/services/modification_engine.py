import json
import logging
import re
import shutil
import uuid
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.services.ai_provider import BaseAIProvider, LocalOllamaProvider, get_ai_provider, strip_code_fences
from app.services.code_generator import _build_backend_scaffolding, _build_purpose_driven_fallback_page, _pascal_case
from app.services.code_validator import (
    _find_missing_react_hooks,
    _repair_invalid_lucide_icons,
    _repair_missing_react_hook_imports,
    repair_project_files_async,
    sanitize_runtime_contracts,
    validate_project_files,
)
from app.services.debugging_loop import run_autonomous_debug_loop
from app.services.project_memory import (
    _is_ignored_context_path,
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

_PLACEHOLDER_PATHS = {
    "",
    "file_path",
    "filepath",
    "filename",
    "file",
    "path",
    "target_file",
    "src/path/to/file.jsx",
    "src/path/to/file.js",
    "path/to/file",
    "path/to/file.jsx",
    "path/to/file.js",
    "example.jsx",
    "example.js",
}
_NO_EXT_ALLOWED = {".gitignore", ".env.example", "Dockerfile"}

IMPACT_ANALYSIS_PROMPT = """You are a Senior Full-Stack Architect analyzing a change request on an existing FORMA application.
Given the project manifest, specification summary, and modification instruction, return JSON listing EVERY file that must be read or created so that components, routes, state, and backend APIs remain connected:
{
  "affected_existing_files": ["src/App.jsx", "src/data/seedData.js"],
  "files_to_create": ["src/pages/NewModulePage.jsx"],
  "rationale": "Brief impact explanation"
}
Return ONLY valid JSON."""

MODIFICATION_SYSTEM_PROMPT = """You are a Senior Full-Stack Architect inside FORMA modifying an existing React + Vite web application.
Understand the full context of the existing files and apply ONLY the requested changes while preserving all unrelated working features.

Return a single valid JSON object matching ONE of these two formats (prefer `patched_files` for small targeted edits on existing files):
{
  "summary": "Brief description of the concrete code changes made",
  "patched_files": {
    "src/data/seedData.js": [
      {"search": "EXACT existing lines from file", "replace": "updated replacement lines"}
    ]
  },
  "modified_files": {},
  "deleted_files": []
}

Strict Rules:
1. Every key in `modified_files` or `patched_files` MUST be an exact file path from the manifest (e.g. `src/data/seedData.js`, `src/components/EntityFormModal.jsx`, `src/App.jsx`, `src/pages/DashboardPage.jsx`, `src/index.css`) or a real new module path (`src/pages/PricingPage.jsx`). NEVER use placeholder keys like `"file_path"` or `"src/path/to/File.jsx"`.
2. In FORMA apps, `<EntityFormModal />` and `<DataTable />` render entity fields dynamically from `ENTITY_SCHEMAS` inside `src/data/seedData.js` (and `backend/src/models/schemas.js`). When adding/editing/removing modal fields or table columns, update `ENTITY_SCHEMAS` (or use `patched_files` with exact `"search"`/`"replace"` snippets).
3. `modified_files` MUST map `{path: complete_source_code_string}` (never an array or prose summary); `patched_files` maps `{path: [{"search": "...", "replace": "..."}]}`.
4. Preserve `import React ... from 'react';` in JSX files and use ONLY supported packages (`react`, `lucide-react`, `clsx`, `tailwind-merge`) plus relative imports.
5. Keep `store?.schemas` lookups object-safe (`store?.getSchema?.(key) || store?.schemas?.[key] || Object.values(store?.schemas || {})[0]`) and pass `store={store}` to page components. If editing a Node backend with `"type": "module"`, use ES `import`/`export` only (never `require()`).
6. Never stub features with `alert()`. Return ONLY valid JSON with no markdown fences."""


def _normalize_rel_path(raw: Any) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _is_valid_project_file_path(path: str, existing_files: Dict[str, str]) -> bool:
    norm = _normalize_rel_path(path)
    low = norm.lower()
    if not norm or low in _PLACEHOLDER_PATHS or ".." in norm.split("/") or " " in norm:
        return False
    if "path/to/" in low or "<" in norm or ">" in norm:
        return False
    if norm in existing_files:
        return True
    name = norm.rsplit("/", 1)[-1]
    if name in _NO_EXT_ALLOWED:
        return True
    return "." in name and len(name.rsplit(".", 1)[-1]) <= 8


def _resolve_target_path(raw_path: Any, existing_files: Dict[str, str]) -> Optional[str]:
    norm = _normalize_rel_path(raw_path)
    if not _is_valid_project_file_path(norm, existing_files):
        return None
    if norm in existing_files:
        return norm
    # Reject hallucinated duplicate entrypoints/stores not present in the project
    low = norm.lower()
    if low in {"src/components/app.js", "src/components/app.jsx", "src/store.js"} or (
        low == "src/app.js" and "src/App.jsx" in existing_files
    ):
        return None
    # Resolve unambiguous basename (e.g. "DashboardPage.jsx" -> "src/pages/DashboardPage.jsx")
    if "/" not in norm:
        matches = [p for p in existing_files if p.rsplit("/", 1)[-1].lower() == norm.lower()]
        if len(matches) == 1:
            return matches[0]
    return norm


def _looks_like_prose_not_code(path: str, content: str) -> bool:
    text = (content or "").strip()
    if not text:
        return True
    if not path.endswith((".js", ".jsx", ".ts", ".tsx", ".py", ".css", ".html", ".json")):
        return False
    if re.match(r"^(?:the provided code|this snippet|here is an explanation|summary of)", text, re.IGNORECASE):
        return True
    if path.endswith((".js", ".jsx", ".ts", ".tsx")):
        if not any(tok in text for tok in ("import ", "export ", "function ", "const ", "let ", "return ", "=>", "<")):
            return True
    if path.endswith(".css") and ("{" not in text or "}" not in text):
        return True
    if path.endswith(".py") and not any(tok in text for tok in ("def ", "class ", "import ", "from ", "=")):
        return True
    return False


def _extract_code_value(val: Any) -> Optional[str]:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        for key in ("content", "code", "source", "text"):
            if isinstance(val.get(key), str):
                return val[key]
    return None


def _apply_text_patches(original: str, raw_patches: Any) -> Optional[str]:
    """Applies one or more search/replace blocks cleanly to an existing file."""
    if not isinstance(original, str) or not original:
        return None
    ops = [raw_patches] if isinstance(raw_patches, dict) else (list(raw_patches) if isinstance(raw_patches, list) else [])
    if not ops:
        return None

    updated = original.replace("\r\n", "\n")
    applied = 0
    for op in ops:
        if not isinstance(op, dict):
            continue
        search = op.get("search") or op.get("old") or op.get("find") or op.get("target")
        replace = op.get("replace")
        if replace is None:
            replace = op.get("new")
        if replace is None:
            replace = op.get("replacement")
        if replace is None:
            replace = op.get("with")
        if not isinstance(search, str) or not search.strip() or not isinstance(replace, str):
            continue

        norm_search = search.replace("\r\n", "\n")
        norm_replace = replace.replace("\r\n", "\n")
        if norm_search in updated:
            updated = updated.replace(norm_search, norm_replace, 1)
            applied += 1
            continue

        # Fallback: trimmed line-by-line match tolerating indentation/whitespace drift
        src_lines = updated.split("\n")
        s_lines = [ln.strip() for ln in norm_search.strip("\n").split("\n") if ln.strip() or len(norm_search.splitlines()) <= 3]
        if not s_lines:
            continue
        raw_s_lines = norm_search.strip("\n").split("\n")
        n_pat = len(raw_s_lines)
        matched_idx = -1
        for i in range(len(src_lines) - n_pat + 1):
            window = src_lines[i : i + n_pat]
            if all(w.strip() == p.strip() for w, p in zip(window, raw_s_lines)):
                matched_idx = i
                break
        if matched_idx >= 0:
            indent_prefix = re.match(r"^(\s*)", src_lines[matched_idx]).group(1) if src_lines[matched_idx] else ""
            rep_lines = norm_replace.strip("\n").split("\n")
            if indent_prefix and rep_lines and not rep_lines[0].startswith((" ", "\t")):
                rep_lines = [indent_prefix + ln if ln.strip() else ln for ln in rep_lines]
            src_lines[matched_idx : matched_idx + n_pat] = rep_lines
            updated = "\n".join(src_lines)
            applied += 1

    return updated if applied > 0 else None


def _coerce_modification_payload(
    result: Any,
    existing_files: Dict[str, str],
) -> Tuple[Dict[str, str], List[str], List[str]]:
    """
    Normalizes varied LLM modification JSON shapes safely without crashing on lists/strings/wrappers.
    Supports full `modified_files` as well as surgical `patched_files` / `patches` / `edits`.
    Returns (valid_modified_files, valid_deleted_files, missing_code_paths).
    """
    if not isinstance(result, dict):
        return {}, [], []

    mod_map: Dict[str, str] = {}
    missing_code_paths: List[str] = []
    deleted_list: List[str] = []

    raw_mod = result.get("modified_files")
    if raw_mod is None:
        raw_mod = result.get("files")
    if isinstance(raw_mod, dict):
        for k, v in raw_mod.items():
            resolved = _resolve_target_path(k, existing_files)
            if not resolved:
                continue
            code_str = _extract_code_value(v)
            if code_str is not None:
                cleaned = strip_code_fences(code_str)
                if not _looks_like_prose_not_code(resolved, cleaned):
                    mod_map[resolved] = cleaned
            elif resolved in existing_files and isinstance(v, (list, dict)):
                patched = _apply_text_patches(existing_files[resolved], v)
                if patched and not _looks_like_prose_not_code(resolved, patched):
                    mod_map[resolved] = patched
    elif isinstance(raw_mod, list):
        for item in raw_mod:
            if isinstance(item, dict):
                raw_p = item.get("path") or item.get("file") or item.get("filename")
                code_str = _extract_code_value(item)
                resolved = _resolve_target_path(raw_p, existing_files)
                if resolved and code_str is not None:
                    cleaned = strip_code_fences(code_str)
                    if not _looks_like_prose_not_code(resolved, cleaned):
                        mod_map[resolved] = cleaned
                elif resolved and resolved in existing_files and (item.get("search") or item.get("old") or item.get("patches")):
                    patched = _apply_text_patches(existing_files[resolved], item.get("patches") or item)
                    if patched and not _looks_like_prose_not_code(resolved, patched):
                        mod_map[resolved] = patched
                elif resolved:
                    missing_code_paths.append(resolved)
            elif isinstance(item, str):
                resolved = _resolve_target_path(item, existing_files)
                if resolved:
                    missing_code_paths.append(resolved)

    for patch_key in ("patched_files", "patches", "edits"):
        raw_patches = result.get(patch_key)
        if isinstance(raw_patches, dict):
            for k, ops in raw_patches.items():
                resolved = _resolve_target_path(k, existing_files)
                if resolved and resolved in existing_files:
                    patched = _apply_text_patches(mod_map.get(resolved, existing_files[resolved]), ops)
                    if patched and not _looks_like_prose_not_code(resolved, patched):
                        mod_map[resolved] = patched
                elif resolved:
                    missing_code_paths.append(resolved)
        elif isinstance(raw_patches, list):
            for item in raw_patches:
                if not isinstance(item, dict):
                    continue
                resolved = _resolve_target_path(item.get("path") or item.get("file") or item.get("filename"), existing_files)
                if resolved and resolved in existing_files:
                    patched = _apply_text_patches(
                        mod_map.get(resolved, existing_files[resolved]),
                        item.get("patches") or item.get("edits") or item,
                    )
                    if patched and not _looks_like_prose_not_code(resolved, patched):
                        mod_map[resolved] = patched
                elif resolved:
                    missing_code_paths.append(resolved)

    raw_ops = result.get("operations")
    if isinstance(raw_ops, list):
        for op in raw_ops:
            if not isinstance(op, dict):
                continue
            op_type = str(op.get("operation") or op.get("type") or "").strip().lower()
            resolved = _resolve_target_path(op.get("path") or op.get("file"), existing_files)
            if not resolved:
                continue
            if op_type in {"create_file", "update_file", "create", "update", "modify", "edit", "patch", ""}:
                code_str = _extract_code_value(op)
                if code_str is not None:
                    cleaned = strip_code_fences(code_str)
                    if not _looks_like_prose_not_code(resolved, cleaned):
                        mod_map[resolved] = cleaned
                elif resolved in existing_files:
                    patched = _apply_text_patches(mod_map.get(resolved, existing_files[resolved]), op)
                    if patched and not _looks_like_prose_not_code(resolved, patched):
                        mod_map[resolved] = patched
            elif op_type in {"delete_file", "delete", "remove"}:
                deleted_list.append(resolved)

    raw_del = result.get("deleted_files")
    if isinstance(raw_del, str):
        raw_del = [raw_del]
    if isinstance(raw_del, list):
        for d in raw_del:
            if isinstance(d, str):
                resolved = _resolve_target_path(d, existing_files)
                if resolved and resolved in existing_files:
                    deleted_list.append(resolved)

    return mod_map, list(dict.fromkeys(deleted_list)), list(dict.fromkeys(missing_code_paths))


_UNRESOLVED_IMPORT_RE = re.compile(r"Unresolved relative import '([^']+)' \(resolved to '([^']+)'\)")


async def _synthesize_missing_imported_modules_async(
    candidate_files: Dict[str, str],
    modified_paths: List[str],
    errors: List[Dict[str, str]],
    instruction: str,
    spec: Optional[Dict[str, Any]],
    provider: BaseAIProvider,
) -> Tuple[Dict[str, str], List[str]]:
    """
    When an LLM modification wires a new page/component import (e.g. `import PricingPage from './pages/PricingPage.jsx'`)
    into an edited file without emitting that new file in `modified_files`, generates the missing module cleanly
    so the edit is complete and passes build/runtime checks. Leaves pre-existing broken imports untouched.
    """
    from app.services.agent_orchestrator import sanitize_llm_page_theme

    updated = dict(candidate_files)
    created_paths: List[str] = []
    mod_set = set(modified_paths)

    for err in errors:
        src_file = err.get("file", "")
        if src_file not in mod_set:
            continue
        m = _UNRESOLVED_IMPORT_RE.search(err.get("error", ""))
        if not m:
            continue
        raw_imp, resolved_rel = m.group(1), m.group(2)
        if not resolved_rel.startswith(("src/pages/", "src/components/")):
            continue
        if not resolved_rel.endswith((".jsx", ".js", ".tsx", ".ts")):
            resolved_rel = f"{resolved_rel}.jsx"
        if resolved_rel in updated or resolved_rel in created_paths:
            continue

        comp_stem = resolved_rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        readable_name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", comp_stem.replace("Page", "")).strip() or comp_stem
        gen_prompt = (
            f"Create the complete React component/page `{resolved_rel}` requested by modification `{instruction}`.\n"
            f"It was imported in `{src_file}` via `{raw_imp}`.\n"
            f"Caller snippet:\n```\n{updated.get(src_file, '')[:1800]}\n```\n"
            "Requirements:\n"
            "- Export default function component (`export default function ...`).\n"
            "- Import React (`import React, { useState } from 'react';`) and use only lucide-react icons.\n"
            "- Accept `{ store = {} }` safely, guard every `store?.` property with optional chaining, and match the existing dark glass/Tailwind theme.\n"
            "Return ONLY valid JavaScript/JSX source code with no markdown fences."
        )
        generated_code = ""
        try:
            raw = await provider.generate(
                prompt=gen_prompt,
                system_prompt="You are a Principal React Engineer. Return ONLY complete valid React JSX source code for the requested module.",
                temperature=0.2,
            )
            generated_code = strip_code_fences(raw or "")
        except Exception as exc:
            logger.warning("Failed generating missing imported module %s: %s", resolved_rel, exc)

        if generated_code.strip() and not _looks_like_prose_not_code(resolved_rel, generated_code):
            generated_code, _ = _repair_invalid_lucide_icons(generated_code)
            generated_code, _ = sanitize_runtime_contracts(generated_code)
            missing_hooks = _find_missing_react_hooks(generated_code)
            if missing_hooks:
                generated_code = _repair_missing_react_hook_imports(generated_code, missing_hooks)
            if resolved_rel.startswith("src/pages/") and spec:
                generated_code = sanitize_llm_page_theme(generated_code, spec)
            probe_val = validate_project_files({**updated, resolved_rel: generated_code})
            mod_errs = [e for e in probe_val.get("errors", []) if e.get("file") == resolved_rel]
            if mod_errs:
                generated_code = ""

        if not generated_code.strip():
            route = "/" + re.sub(r"[^a-z0-9]+", "-", readable_name.lower()).strip("-")
            generated_code = _build_purpose_driven_fallback_page(
                {
                    "name": readable_name,
                    "route": route,
                    "purpose": f"{readable_name} module ({instruction[:90]})",
                    "entities_used": [],
                    "interactive_actions": [f"Create {readable_name}", "Filter", "Export CSV"],
                },
                spec or {"entities": [], "color_palette": {}},
            )
            if resolved_rel.startswith("src/components/") and f"function {comp_stem}" not in generated_code:
                generated_code = re.sub(r"function\s+[A-Za-z0-9_]+\s*\(", f"function {comp_stem}(", generated_code, count=1)

        updated[resolved_rel] = generated_code
        created_paths.append(resolved_rel)

        # Keep seedData.js navigation in sync when a new page module is added
        if resolved_rel.startswith("src/pages/") and "src/data/seedData.js" in updated:
            route = "/" + re.sub(r"[^a-z0-9]+", "-", readable_name.lower()).strip("-")
            sd = updated["src/data/seedData.js"]
            if f'"route": "{route}"' not in sd and f"'{route}'" not in sd:
                new_page_json = json.dumps(
                    {"name": readable_name, "route": route, "purpose": f"{readable_name} module", "icon": "Layers"},
                    indent=6,
                )
                sd2 = re.sub(r'("pages":\s*\[)', rf'\g<1>\n    {new_page_json},', sd, count=1)
                if sd2 != sd:
                    updated["src/data/seedData.js"] = sd2
                    if "src/data/seedData.js" not in created_paths:
                        created_paths.append("src/data/seedData.js")

    return updated, created_paths


def _format_compact_file_index(index_files: Dict[str, Any], limit: int = 35) -> str:
    lines: List[str] = []
    for path, meta in list(index_files.items())[:limit]:
        if _is_ignored_context_path(path):
            continue
        exports = ", ".join((meta.get("exports") or [])[:5])
        exp_str = f" | exports: {exports}" if exports else ""
        lines.append(f"- {path} [{meta.get('layer', 'other')}{exp_str}]")
    return "\n".join(lines)


def _format_relevant_files_block(relevant: Dict[str, str]) -> str:
    blocks: List[str] = []
    for path, content in relevant.items():
        blocks.append(f"=== FILE: {path} ===\n{content}")
    return "\n\n".join(blocks)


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


_NON_FIELD_NOUNS = {
    "page", "pages", "section", "sections", "module", "modules", "tab", "tabs",
    "banner", "card", "button", "chart", "widget", "header", "footer", "sidebar",
    "navbar", "theme", "toggle", "dark mode", "light mode", "modal", "form", "table",
}


def _extract_js_json_export(text: str, const_name: str) -> Optional[Tuple[int, int, Any]]:
    m = re.search(rf"export\s+const\s+{re.escape(const_name)}\s*=\s*", text)
    if not m:
        return None
    start_pos = m.end()
    try:
        obj, offset = json.JSONDecoder().raw_decode(text[start_pos:])
        return start_pos, start_pos + offset, obj
    except Exception:
        return None


def _infer_field_spec(raw_field_name: str, existing_fields: List[Dict[str, Any]], is_required: bool = False) -> Dict[str, Any]:
    cleaned = re.sub(r"\b(?:optional|required|mandatory|new|the|a|an)\b", "", raw_field_name, flags=re.IGNORECASE).strip(" _-\"'")
    tokens = [t for t in re.split(r"[^a-zA-Z0-9]+", cleaned) if t]
    uses_snake = any("_" in str(f.get("name", "")) for f in existing_fields)
    if uses_snake or len(tokens) > 1:
        field_key = "_".join(t.lower() for t in tokens) if uses_snake else (
            tokens[0].lower() + "".join(t.capitalize() for t in tokens[1:]) if tokens else "customField"
        )
    else:
        field_key = tokens[0].lower() if tokens else "customField"
    label = " ".join(t.capitalize() for t in tokens) or field_key.replace("_", " ").title()
    low = field_key.lower()
    if "email" in low:
        ftype, ex = "email", "user@example.com"
    elif any(k in low for k in ("date", "dob", "birth", "deadline", "schedule")):
        ftype, ex = "date", "2026-06-15"
    elif any(k in low for k in ("fee", "price", "cost", "amount", "salary", "budget", "tuition")):
        ftype, ex = "currency", 250
    elif any(k in low for k in ("age", "count", "qty", "quantity", "credits", "score", "marks", "year", "gpa")):
        ftype, ex = "number", 1
    elif any(k in low for k in ("address", "bio", "description", "notes", "comment", "remarks")):
        ftype, ex = "textarea", f"Enter {label.lower()}"
    elif "status" in low:
        ftype, ex = "status", "Active"
    elif any(k in low for k in ("phone", "mobile", "contact")):
        ftype, ex = "text", "+1 (555) 234-5678"
    else:
        ftype, ex = "text", f"Enter {label.lower()}"
    return {
        "name": field_key,
        "label": label,
        "type": ftype,
        "required": bool(is_required),
        "options": ["Active", "Pending", "Completed"] if ftype == "status" else [],
        "example": ex,
    }


def _apply_entity_field_modification(
    updated: Dict[str, str],
    instruction: str,
    actions_taken: List[str],
    modified_paths: List[str],
) -> None:
    """
    Handles add/remove entity field requests targeting Add/Edit modals, forms, or table columns
    by updating `ENTITY_SCHEMAS` (+ `APP_SPEC.databaseCollections`, `SEED_RECORDS`, and backend schemas).
    """
    seed_code = updated.get("src/data/seedData.js")
    if not seed_code:
        return
    parsed_schemas = _extract_js_json_export(seed_code, "ENTITY_SCHEMAS")
    if not parsed_schemas or not isinstance(parsed_schemas[2], dict) or not parsed_schemas[2]:
        return
    schemas_dict: Dict[str, Any] = parsed_schemas[2]
    ins = instruction.strip()
    ins_low = ins.lower()

    is_remove = bool(re.search(r"\b(?:remove|delete|drop|hide)\b", ins_low)) and not bool(
        re.search(r"\b(?:add|include|insert|create|put)\b", ins_low)
    )
    field_phrase: Optional[str] = None
    if is_remove:
        m = re.search(
            r"\b(?:remove|delete|drop|hide)\s+(?:the\s+)?(?:(?:fe?ild|fild|field|column|coloumn|input)\s+(?:of|for|named|called)?\s*)?([a-zA-Z][a-zA-Z0-9_\s-]{1,32}?)(?:\s+(?:fe?ild|fild|field|column|coloumn|input))?(?=\s+(?:in|to|into|on|for|inside|from)\b|$)",
            ins,
            re.IGNORECASE,
        )
        if m:
            field_phrase = m.group(1).strip()
    else:
        for pat in (
            r"\b(?:add|include|insert|create|put)\s+(?:a\s+|an\s+|the\s+|new\s+)?(?:(?:optional|required|mandatory)\s+)?(?:fe?ild|fild|field|column|coloumn|input|attribute|property)\s+(?:of|for|named|called|as)?\s*([a-zA-Z][a-zA-Z0-9_\s-]{1,32}?)(?=\s+(?:in|to|into|on|for|inside|from|under|within)\b|$)",
            r"\b(?:add|include|insert|create|put)\s+(?:a\s+|an\s+|the\s+|new\s+)?(?:(?:optional|required|mandatory)\s+)?([a-zA-Z][a-zA-Z0-9_\s-]{1,32}?)\s+(?:fe?ild|fild|field|column|coloumn|input)\b(?=\s+(?:in|to|into|on|for|inside|from|under|within)\b|$)",
            r"\b(?:add|include|insert|create|put)\s+(?:a\s+|an\s+|the\s+|new\s+)?([a-zA-Z][a-zA-Z0-9_\s-]{1,28}?)\s+(?:in|to|into|on|inside)\s+(?:the\s+)?(?:add\s+|new\s+|edit\s+|create\s+)?[a-zA-Z0-9_\s-]{1,30}?\s+(?:modal|form|table|schema)\b",
        ):
            m = re.search(pat, ins, re.IGNORECASE)
            if m:
                field_phrase = m.group(1).strip()
                break

    if not field_phrase:
        return
    phrase_low = re.sub(r"\s+", " ", field_phrase.lower()).strip()
    if not phrase_low or phrase_low in _NON_FIELD_NOUNS or any(tok in phrase_low.split() for tok in ("page", "section", "module", "banner", "dark mode", "light mode")):
        return

    # Match target entity in ENTITY_SCHEMAS by exact alias, camel/snake sub-token, or singular/plural match
    target_key: Optional[str] = None
    best_score = -1
    ins_tokens = {
        t
        for t in re.split(r"[^a-z0-9]+", ins_low)
        if len(t) >= 3 and t not in _NON_FIELD_NOUNS and t not in {"add", "the", "new", "edit", "create", "remove", "delete", "for", "and", "with"}
    }
    for e_key, e_val in schemas_dict.items():
        if not isinstance(e_val, dict):
            continue
        raw_names = [
            e_key,
            str(e_val.get("name") or ""),
            str(e_val.get("pluralName") or ""),
        ]
        aliases = set()
        sub_tokens = set()
        for rn in raw_names:
            r_low = rn.strip().lower()
            if r_low:
                aliases.add(r_low)
                if r_low.endswith("s") and len(r_low) > 2:
                    aliases.add(r_low[:-1])
            parts = [p.lower() for p in re.split(r"[^a-zA-Z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", rn)) if len(p) >= 3]
            for pt in parts:
                sub_tokens.add(pt)
                if pt.endswith("s") and len(pt) > 3:
                    sub_tokens.add(pt[:-1])
        for alias in aliases:
            if len(alias) > 1 and re.search(rf"\b{re.escape(alias)}\b", ins_low):
                score = 100 + len(alias)
                if score > best_score:
                    target_key = e_key
                    best_score = score
        for st in sub_tokens:
            if st in ins_tokens or (st + "s") in ins_tokens:
                score = 50 + len(st)
                if score > best_score:
                    target_key = e_key
                    best_score = score
    if target_key is None and len(schemas_dict) == 1:
        target_key = next(iter(schemas_dict.keys()))
    if not target_key:
        return

    ent_obj = schemas_dict[target_key]
    existing_fields = list(ent_obj.get("fields") or [])
    new_spec = _infer_field_spec(field_phrase, existing_fields, is_required=("required" in ins_low or "mandatory" in ins_low))
    norm_new = re.sub(r"[^a-z0-9]+", "", new_spec["name"].lower())

    changed_seed = False
    if is_remove:
        kept = [
            f for f in existing_fields
            if re.sub(r"[^a-z0-9]+", "", str(f.get("name", "")).lower()) != norm_new
        ]
        if len(kept) != len(existing_fields):
            ent_obj["fields"] = kept
            changed_seed = True
    else:
        already = any(
            re.sub(r"[^a-z0-9]+", "", str(f.get("name", "")).lower()) == norm_new
            for f in existing_fields
            if isinstance(f, dict)
        )
        if not already:
            existing_fields.append(new_spec)
            ent_obj["fields"] = existing_fields
            changed_seed = True

    if not changed_seed:
        return

    s_start, s_end, _ = parsed_schemas
    seed_code = seed_code[:s_start] + json.dumps(schemas_dict, indent=2) + seed_code[s_end:]

    parsed_app = _extract_js_json_export(seed_code, "APP_SPEC")
    if parsed_app and isinstance(parsed_app[2], dict):
        app_obj = parsed_app[2]
        for col in app_obj.get("databaseCollections") or []:
            if isinstance(col, dict) and str(col.get("name", "")).lower() == target_key.lower():
                fnames = list(col.get("fields") or [])
                if is_remove:
                    col["fields"] = [fn for fn in fnames if re.sub(r"[^a-z0-9]+", "", str(fn).lower()) != norm_new]
                elif new_spec["name"] not in fnames:
                    fnames.append(new_spec["name"])
                    col["fields"] = fnames
        a_start, a_end, _ = parsed_app
        seed_code = seed_code[:a_start] + json.dumps(app_obj, indent=2) + seed_code[a_end:]

    parsed_records = _extract_js_json_export(seed_code, "SEED_RECORDS")
    if parsed_records and isinstance(parsed_records[2], dict) and isinstance(parsed_records[2].get(target_key), list):
        rec_map = parsed_records[2]
        for idx, row in enumerate(rec_map[target_key]):
            if not isinstance(row, dict):
                continue
            if is_remove:
                for k in list(row.keys()):
                    if re.sub(r"[^a-z0-9]+", "", k.lower()) == norm_new:
                        row.pop(k, None)
            elif new_spec["name"] not in row:
                row[new_spec["name"]] = (
                    new_spec["example"]
                    if isinstance(new_spec["example"], (int, float))
                    else (f"Sample {new_spec['label']} {idx + 1}" if new_spec["type"] in {"text", "textarea"} else new_spec["example"])
                )
        r_start, r_end, _ = parsed_records
        seed_code = seed_code[:r_start] + json.dumps(rec_map, indent=2) + seed_code[r_end:]

    updated["src/data/seedData.js"] = seed_code
    if "src/data/seedData.js" not in modified_paths:
        modified_paths.append("src/data/seedData.js")

    # Sync Node Express schema file if present
    be_schemas_path = "backend/src/models/schemas.js"
    if be_schemas_path in updated:
        be_parsed = _extract_js_json_export(updated[be_schemas_path], "ENTITY_SCHEMAS")
        if be_parsed and isinstance(be_parsed[2], dict) and target_key in be_parsed[2]:
            be_obj = be_parsed[2]
            be_fields = list(be_obj[target_key].get("fields") or [])
            if is_remove:
                be_obj[target_key]["fields"] = [
                    f for f in be_fields if re.sub(r"[^a-z0-9]+", "", str(f.get("name", "")).lower()) != norm_new
                ]
            else:
                if not any(re.sub(r"[^a-z0-9]+", "", str(f.get("name", "")).lower()) == norm_new for f in be_fields if isinstance(f, dict)):
                    be_fields.append(new_spec)
                    be_obj[target_key]["fields"] = be_fields
            bs_start, bs_end, _ = be_parsed
            updated[be_schemas_path] = updated[be_schemas_path][:bs_start] + json.dumps(be_obj, indent=2) + updated[be_schemas_path][bs_end:]
            if be_schemas_path not in modified_paths:
                modified_paths.append(be_schemas_path)

    verb = "Removed" if is_remove else "Added"
    actions_taken.append(f"{verb} field `{new_spec['name']}` ({new_spec['label']}) in `{target_key}` modal/table schema")


def _extract_full_export_stmt(text: str, const_name: str) -> Optional[str]:
    m = re.search(rf"export\s+const\s+{re.escape(const_name)}\s*=\s*", text)
    if not m:
        return None
    parsed = _extract_js_json_export(text, const_name)
    if parsed:
        _, end_pos, _ = parsed
        tail = text[end_pos:]
        semi_m = re.match(r"\s*;", tail)
        end_full = end_pos + (semi_m.end() if semi_m else 0)
        return text[m.start() : end_full]
    return None


def _preserve_seed_and_required_exports(
    candidate_files: Dict[str, str],
    original_files: Dict[str, str],
    modified_paths: List[str],
) -> None:
    """Restores dropped canonical exports (e.g. APP_SPEC, ROLES, SEED_RECORDS) if an LLM truncated seedData.js."""
    seed_path = "src/data/seedData.js"
    if seed_path in modified_paths and seed_path in original_files and seed_path in candidate_files:
        orig_seed = original_files[seed_path]
        cur_seed = candidate_files[seed_path]
        restored_blocks: List[str] = []
        for export_name in ("APP_SPEC", "ROLES", "ENTITY_SCHEMAS", "SEED_RECORDS"):
            has_now = bool(re.search(rf"\bexport\s+(?:const|let|var)\s+{export_name}\b", cur_seed))
            if not has_now:
                stmt = _extract_full_export_stmt(orig_seed, export_name)
                if stmt:
                    restored_blocks.append(stmt)
        if restored_blocks:
            candidate_files[seed_path] = cur_seed.rstrip() + "\n\n" + "\n\n".join(restored_blocks) + "\n"


def _apply_dashboard_stats_fix(
    updated: Dict[str, str],
    instruction: str,
    actions_taken: List[str],
    modified_paths: List[str],
) -> None:
    """Fixes dashboard/KPI record counts that read missing `store.stats` or mismatched singular/plural keys."""
    ins_low = (instruction or "").lower()
    wants_count_fix = any(
        tok in ins_low
        for tok in ("count", "counts", "showing 0", "always 0", "0 ", "total", "stats", "kpi", "metric")
    )
    if not wants_count_fix:
        return

    entity_aliases: Dict[str, str] = {}
    seed_code = updated.get("src/data/seedData.js", "")
    parsed_es = _extract_js_json_export(seed_code, "ENTITY_SCHEMAS") if seed_code else None
    if parsed_es and isinstance(parsed_es[2], dict):
        for ek, ev in parsed_es[2].items():
            if not isinstance(ev, dict):
                continue
            entity_aliases[ek.lower()] = ek
            if ek.lower().endswith("s") and len(ek) > 2:
                entity_aliases[ek.lower()[:-1]] = ek
            for nm_field in ("name", "pluralName"):
                nv = str(ev.get(nm_field) or "").strip().lower()
                if nv:
                    entity_aliases[nv] = ek

    # 1. Ensure `src/hooks/useAppStore.js` computes and exposes reactive `stats`
    stats_changed = False
    store_path = "src/hooks/useAppStore.js"
    if store_path in updated:
        store_code = updated[store_path]
        if "stats," not in store_code and "stats:" not in store_code and "records: safeRecords" in store_code:
            stats_block = (
                "  const stats = useMemo(() => {\n"
                "    const counts = {};\n"
                "    Object.keys(safeRecords).forEach((k) => {\n"
                "      const len = Array.isArray(safeRecords[k]) ? safeRecords[k].length : 0;\n"
                "      counts[k] = len;\n"
                "      const sch = ENTITY_SCHEMAS && ENTITY_SCHEMAS[k];\n"
                "      if (sch && sch.name) counts[String(sch.name).toLowerCase()] = len;\n"
                "      if (k.endsWith('s') && k.length > 2) counts[k.slice(0, -1).toLowerCase()] = len;\n"
                "    });\n"
                "    return counts;\n"
                "  }, [safeRecords]);\n\n"
                "  return {\n"
                "    stats,"
            )
            store_code = store_code.replace("  return {\n", stats_block + "\n", 1)
            updated[store_path] = store_code
            if store_path not in modified_paths:
                modified_paths.append(store_path)
            stats_changed = True

    # 2. Fix pages referencing `store?.stats?.<key>` or mismatched `store?.records?.<key>`
    def _resolve_entity_key(raw_k: str) -> str:
        kl = raw_k.lower()
        if kl in entity_aliases:
            return entity_aliases[kl]
        for alias_k, canonical in entity_aliases.items():
            if len(kl) >= 4 and len(alias_k) >= 4 and (kl[:5] == alias_k[:5] or kl in alias_k or alias_k in kl):
                return canonical
        return raw_k

    for path in sorted(list(updated.keys())):
        if not (path.startswith("src/pages/") and path.endswith(".jsx")):
            continue
        code = updated[path]
        orig = code
        if ".stats" in code or re.search(r"\bstats\??\.[A-Za-z0-9_$]+", code):
            code = re.sub(
                r"(?<!\?\?\s)\bstore\??\.stats\??\.([A-Za-z0-9_$]+)\b",
                lambda m: f"(store?.records?.{_resolve_entity_key(m.group(1))}?.length ?? store?.stats?.{_resolve_entity_key(m.group(1))} ?? 0)",
                code,
            )
            code = re.sub(
                r"(?<!\?\?\s)(?<!store\.)(?<!store\?\.)\bstats\??\.([A-Za-z0-9_$]+)\b",
                lambda m: f"(store?.records?.{_resolve_entity_key(m.group(1))}?.length ?? 0)",
                code,
            )
        if ".records" in code and entity_aliases:
            code = re.sub(
                r"\b(store\??\.records\??\.)([A-Za-z0-9_$]+)\b",
                lambda m: f"{m.group(1)}{_resolve_entity_key(m.group(2))}",
                code,
            )
        if path == "src/pages/DashboardPage.jsx" and "schemas" not in code and "stats" not in code and ">0<" in code:
            # Replace static placeholder `>0<` inside AI Dashboard cards with first matching entity count
            first_ent = next(iter(dict.fromkeys(entity_aliases.values())), "students")
            code = code.replace(">0<", f">{{Array.isArray(store?.records?.{first_ent}) ? store.records.{first_ent}.length : 0}}<", 1)
        if code == orig and path == "src/pages/DashboardPage.jsx" and ("always 0" in ins_low or "showing 0" in ins_low or "count" in ins_low):
            # Ensure DashboardPage reads live counts across all schemas even if an AI page omitted stats/other entities
            if "store?.records?.[k]" not in code and "return (" in code:
                kpi_strip = (
                    "      <div className=\"grid grid-cols-2 sm:grid-cols-4 gap-3\">\n"
                    "        {Object.entries(store?.schemas || {}).slice(0, 4).map(([k, s]) => (\n"
                    "          <div key={k} className=\"p-4 rounded-xl border border-white/10 bg-black/20\">\n"
                    "            <div className=\"text-xs opacity-70\">{s?.pluralName || s?.name || k}</div>\n"
                    "            <div className=\"text-2xl font-bold mt-1\">{Array.isArray(store?.records?.[k]) ? store.records[k].length : 0}</div>\n"
                    "          </div>\n"
                    "        ))}\n"
                    "      </div>\n"
                )
                code = re.sub(r"(<div\b[^>]*>\s*)", r"\1\n" + kpi_strip, code.split("return (", 1)[1], count=1)
                if "return (" in orig:
                    code = orig.split("return (", 1)[0] + "return (" + code
        if code != orig:
            updated[path] = code
            if path not in modified_paths:
                modified_paths.append(path)
            stats_changed = True

    if stats_changed:
        actions_taken.append("Synchronized live record counts (`store.stats` & `store.records.<entity>.length`)")


def _apply_structural_modification(
    files: Dict[str, str],
    instruction: str,
    spec: Optional[Dict[str, Any]] = None,
    selected_element: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, str], List[str], str]:
    """
    Offline fallback modifier used ONLY when no external LLM is configured or LLM fails.
    Updates CSS theme tokens, entity modal/table fields, dashboard counts, wires new generic
    purpose-driven pages into App.jsx & seedData.js, and updates backend models when requested.
    """
    ins = instruction.lower()
    updated = dict(files)
    modified_paths: List[str] = []
    actions_taken: List[str] = []

    # 0. Entity Modal / Form / Table Field additions or removals + Dashboard record count fixes
    _apply_entity_field_modification(updated, instruction, actions_taken, modified_paths)
    _apply_dashboard_stats_fix(updated, instruction, actions_taken, modified_paths)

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
        elif "backend/main.py" not in updated and "backend/server.js" not in updated and not modified_paths and spec:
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
    2. When LLM is configured: analyzes impacted files -> sends clean readable file blocks ->
       coerces varied LLM JSON formats safely -> sanitizes & validates -> runs live syntax/build/React
       runtime verification & autonomous repair before returning.
    3. When offline (or if a local model fails to emit valid file keys on a deterministic rule):
       runs structural modifier and validates result.
    """
    active_provider = provider or get_ai_provider()
    proj_memory: Optional[Dict[str, Any]] = None
    if project_id:
        proj_root = workspace_manager.get_project_root(project_id, create=False)
        if proj_root.exists():
            proj_memory = load_project_context(proj_root)

    if active_provider.is_llm:
        manifest = [p for p in sorted(files.keys()) if not _is_ignored_context_path(p)]
        is_local = isinstance(active_provider, LocalOllamaProvider)
        ins_low_fast = (instruction or "").lower()
        if (
            is_local
            and "src/data/seedData.js" in files
            and not any(w in ins_low_fast for w in ("custom component", "redesign", "animation", "layout", "css", "gradient", "chart"))
        ):
            fast_files = dict(files)
            fast_actions: List[str] = []
            fast_mods: List[str] = []
            _apply_entity_field_modification(fast_files, instruction, fast_actions, fast_mods)
            _apply_dashboard_stats_fix(fast_files, instruction, fast_actions, fast_mods)
            if fast_mods:
                fast_val = validate_project_files(fast_files)
                if fast_val["valid"]:
                    fast_summary = "; ".join(fast_actions) or "Updated entity field schema"
                    if project_id:
                        dbg = await run_autonomous_debug_loop(
                            project_id=project_id,
                            files=fast_val["files"],
                            provider=active_provider,
                            spec=spec,
                            run_live_build=bool(settings.RUN_LIVE_BUILD_VALIDATION),
                            install_deps=False,
                            max_iterations=1,
                        )
                        if not dbg["success"]:
                            raise RuntimeError(f"Modified project failed build/runtime verification: {dbg['validation'].get('errors')}")
                        fast_val["files"] = dbg["files"]
                        root = workspace_manager.get_project_root(project_id, create=True)
                        ctx = proj_memory or build_project_context(project_id, (spec or {}).get("description", ""), fast_val["files"], spec=spec)
                        ctx["module_exports"] = build_project_index(fast_val["files"], spec=spec)["files"]
                        ctx = record_modification(ctx, instruction, fast_mods, fast_summary)
                        save_project_context(root, ctx)
                    return fast_val["files"], fast_mods, fast_summary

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
            max_chars=11000 if is_local else None,
        )
        schema_note = ""
        if "src/data/seedData.js" in files and "src/data/seedData.js" not in relevant:
            parsed_es = _extract_js_json_export(files["src/data/seedData.js"], "ENTITY_SCHEMAS")
            if parsed_es:
                schema_note = (
                    "\n=== EXCERPT: src/data/seedData.js (ENTITY_SCHEMAS) ===\n"
                    f"export const ENTITY_SCHEMAS = {json.dumps(parsed_es[2], indent=2)[:5000]};\n"
                )
        proj_index = build_project_index(files, spec=spec)
        compact_index = _format_compact_file_index(proj_index["files"], limit=28 if is_local else 50)
        memory_notes = ""
        if proj_memory:
            compact_mem = {
                "original_requirements": str(proj_memory.get("original_requirements", ""))[:220],
                "recent_modifications": (proj_memory.get("modifications") or [])[-3:],
                "known_errors": (proj_memory.get("known_errors") or [])[-3:],
            }
            memory_notes = f"\nProject Context:\n{json.dumps(compact_mem, indent=2)}\n"

        edit_prompt = (
            f"Modification Instruction: {instruction}\n"
            + (f"Selected UI Element Context: {json.dumps(selected_element)}\n" if selected_element else "")
            + memory_notes
            + f"\nProject Files Manifest ({len(manifest)} files):\n{compact_index}\n"
            + f"\nRelevant File Contents ({ctx_summary['used_chars']} chars):\n{_format_relevant_files_block(relevant)}\n{schema_note}\n"
            + "Apply the modification instruction directly by patching or editing real files from the manifest.\n"
            + 'Return ONE valid JSON object using either `"patched_files": {"exact/path": [{"search": "exact existing snippet", "replace": "updated snippet"}]}` OR `"modified_files": {"exact/path": "FULL updated file code"}`, plus `"summary"` and `"deleted_files": []`.\n'
            + 'CRITICAL: Keys MUST be real file paths from the manifest (never arrays and never placeholder keys like "file_path").'
        )
        try:
            result = await active_provider.generate_json(
                prompt=edit_prompt,
                system_prompt=MODIFICATION_SYSTEM_PROMPT,
                temperature=0.2,
                max_retries=0 if is_local else None,
            )
        except Exception as exc:
            err_upper = str(exc).upper()
            if any(tok in err_upper for tok in ("OLLAMA_DISCONNECTED", "OLLAMA_UNREACHABLE", "401", "403", "API_KEY_INVALID")):
                raise
            logger.warning("Primary modification JSON generation failed cleanly (%s); trying patch retry.", exc)
            result = {}
        mod_map, deleted_list, missing_code_paths = _coerce_modification_payload(result, files)

        if not mod_map and not deleted_list:
            suggested_targets = [p for p in (missing_code_paths or impacted_paths or list(relevant.keys())) if p in files][:4]
            if not suggested_targets:
                suggested_targets = [p for p in manifest if p.startswith("src/")][:3]
            first_target = suggested_targets[0] if suggested_targets else "src/App.jsx"
            retry_files = _select_relevant_files(
                {k: files[k] for k in suggested_targets if k in files},
                instruction,
                impacted_paths=suggested_targets,
                max_chars=16000 if is_local else 32000,
            )
            retry_prompt = (
                f"Your previous JSON did not include valid code edits for `{instruction}`.\n"
                f"Use `" + 'patched_files' + f"` with exact search/replace snippets (or `" + 'modified_files' + f"`) targeting: {json.dumps(suggested_targets)}.\n"
                f"Return ONLY JSON matching:\n"
                f'{{"summary": "Applied requested update", "patched_files": {{"{first_target}": [{{"search": "EXACT existing lines from file", "replace": "UPDATED lines"}}]}}, "deleted_files": []}}\n'
                f"Do NOT return an array, do NOT summarize without editing code, and do NOT use `" + 'file_path' + "` as a key.\n\n"
                + f"Target File Contents:\n{_format_relevant_files_block(retry_files)}"
                + (f"\n{schema_note}" if schema_note and "src/data/seedData.js" not in retry_files else "")
            )
            try:
                result = await active_provider.generate_json(
                    prompt=retry_prompt,
                    system_prompt=MODIFICATION_SYSTEM_PROMPT,
                    temperature=0.1,
                    max_retries=0,
                )
                mod_map, deleted_list, _ = _coerce_modification_payload(result, files)
            except Exception as retry_exc:
                logger.warning("Modification retry failed cleanly: %s", retry_exc)

        if not mod_map and not deleted_list:
            base_val = validate_project_files(files)
            if base_val["valid"]:
                fallback_updated, fallback_mods, fallback_summary = _apply_structural_modification(
                    files=files, instruction=instruction, spec=spec, selected_element=selected_element
                )
                if fallback_mods:
                    logger.info("LLM modification yielded no valid file keys; using validated structural modification (%s).", fallback_mods)
                    mod_map = {p: fallback_updated[p] for p in fallback_mods if p in fallback_updated}
                    result = {"summary": fallback_summary}
            if not mod_map and not deleted_list:
                raise RuntimeError(
                    "AI modification did not return valid code updates for any project file. "
                    "Try a more specific file or visual change request."
                )

        from app.services.agent_orchestrator import sanitize_llm_page_theme

        candidate_files = dict(files)
        for del_path in deleted_list:
            candidate_files.pop(del_path, None)

        modified_paths: List[str] = []
        for path, content in mod_map.items():
            if isinstance(content, str) and content.strip():
                cleaned_content = strip_code_fences(content)
                if path.startswith("src/") and path.endswith((".js", ".jsx", ".ts", ".tsx")):
                    if path == "src/App.jsx" and "store" in cleaned_content:
                        cleaned_content = re.sub(
                            r"<([A-Z][A-Za-z0-9_]*Page)\s*/>",
                            r"<\1 store={store} />",
                            cleaned_content,
                        )
                    cleaned_content, _ = _repair_invalid_lucide_icons(cleaned_content)
                    cleaned_content, _ = sanitize_runtime_contracts(cleaned_content)
                    missing_hooks = _find_missing_react_hooks(cleaned_content)
                    if missing_hooks:
                        cleaned_content = _repair_missing_react_hook_imports(cleaned_content, missing_hooks)
                if path.startswith("src/pages/") and spec:
                    cleaned_content = sanitize_llm_page_theme(cleaned_content, spec)
                candidate_files[path] = cleaned_content
                modified_paths.append(path)

        _preserve_seed_and_required_exports(candidate_files, files, modified_paths)
        validation = validate_project_files(candidate_files)
        repair_notes: List[str] = []
        if not validation["valid"]:
            synthesized_files, extra_created = await _synthesize_missing_imported_modules_async(
                candidate_files=validation["files"],
                modified_paths=modified_paths,
                errors=validation.get("errors") or [],
                instruction=instruction,
                spec=spec,
                provider=active_provider,
            )
            if extra_created:
                for p in extra_created:
                    if p not in modified_paths:
                        modified_paths.append(p)
                repair_notes.append(f"Auto-created imported module(s): {', '.join(extra_created)}")
                validation = validate_project_files(synthesized_files)

        if not validation["valid"]:
            repaired, repair_notes_inner = await repair_project_files_async(
                validation["files"],
                validation,
                active_provider,
                allow_llm=not is_local,
            )
            repair_notes.extend(repair_notes_inner)
            validation = validate_project_files(repaired)
            if not validation["valid"]:
                # Prune hallucinated brand-new files not present originally and not imported anywhere else
                err_files = {e.get("file", "") for e in (validation.get("errors") or []) if e.get("file")}
                prunable = []
                for ef in err_files:
                    if ef not in files and ef in validation["files"]:
                        stem = ef.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                        referenced = any(
                            stem in content
                            for p_other, content in validation["files"].items()
                            if p_other != ef and p_other not in err_files
                        )
                        if not referenced:
                            prunable.append(ef)
                if prunable:
                    pruned_map = {k: v for k, v in validation["files"].items() if k not in prunable}
                    modified_paths = [m for m in modified_paths if m not in prunable]
                    repair_notes.append(f"Removed unreferenced invalid file(s): {', '.join(prunable)}")
                    validation = validate_project_files(pruned_map)
            if not validation["valid"] or not modified_paths:
                fb_updated, fb_mods, fb_summary = _apply_structural_modification(
                    files=files, instruction=instruction, spec=spec, selected_element=selected_element
                )
                if fb_mods:
                    fb_val = validate_project_files(fb_updated)
                    if fb_val["valid"]:
                        validation = fb_val
                        modified_paths = list(fb_mods)
                        result = {"summary": fb_summary}
                if not validation["valid"]:
                    if project_id and proj_memory:
                        updated_mem = record_error_and_fix(proj_memory, validation["errors"])
                        save_project_context(workspace_manager.get_project_root(project_id, create=False), updated_mem)
                    raise RuntimeError(f"Modified project failed validation: {validation['errors']}")
                if not modified_paths:
                    raise RuntimeError(
                        "AI modification did not return valid code updates for any project file. "
                        "Try a more specific file or visual change request."
                    )

        # Run live syntax, Vite build & React runtime render verification + repair loop before returning
        if project_id:
            dbg = await run_autonomous_debug_loop(
                project_id=project_id,
                files=validation["files"],
                provider=active_provider,
                spec=spec,
                run_live_build=bool(settings.RUN_LIVE_BUILD_VALIDATION),
                install_deps=False,
                max_iterations=1 if is_local else 2,
            )
            validation = dbg["validation"]
            if not dbg["success"]:
                if proj_memory:
                    updated_mem = record_error_and_fix(proj_memory, validation.get("errors") or [])
                    save_project_context(workspace_manager.get_project_root(project_id, create=False), updated_mem)
                raise RuntimeError(f"Modified project failed build/runtime verification: {validation.get('errors')}")
            validation["files"] = dbg["files"]
            for p in modified_paths + [k for k in dbg["files"] if dbg["files"].get(k) != files.get(k)]:
                if p not in modified_paths:
                    modified_paths.append(p)
        elif settings.RUN_LIVE_BUILD_VALIDATION and any(p.endswith((".jsx", ".tsx")) for p in modified_paths):
            # Lightweight ephemeral frontend-only JSX syntax & runtime check scoped to modified modules
            from app.services.sandbox_runner import sandbox_runner as _sr

            eph_id = f"tmp-edit-{uuid.uuid4().hex[:10]}"
            mod_set = set(modified_paths)
            try:
                workspace_manager.sync_files(eph_id, validation["files"])
                fe_res = await _sr.run_frontend_syntax_and_runtime_check(eph_id)
                fe_errs = [e for e in (fe_res.get("errors") or []) if e.get("file") in mod_set]
                if fe_errs:
                    if active_provider.is_llm:
                        candidate_patch = dict(validation["files"])
                        for err in fe_errs[:2]:
                            ep = err.get("file")
                            if ep and ep in candidate_patch:
                                fixed = await active_provider.generate(
                                    prompt=f"Fix JSX/runtime error in `{ep}`:\n{err.get('error')}\n\nCode:\n{candidate_patch[ep]}\nReturn valid JSX only.",
                                    system_prompt="Return complete valid React JSX code only.",
                                    temperature=0.1,
                                )
                                cleaned_fix = strip_code_fences(fixed)
                                if cleaned_fix.strip():
                                    cleaned_fix, _ = sanitize_runtime_contracts(cleaned_fix)
                                    candidate_patch[ep] = cleaned_fix
                        recheck_val = validate_project_files(candidate_patch)
                        if recheck_val["valid"]:
                            validation = recheck_val
                            workspace_manager.sync_files(eph_id, validation["files"])
                            fe_res2 = await _sr.run_frontend_syntax_and_runtime_check(eph_id)
                            fe_errs = [e for e in (fe_res2.get("errors") or []) if e.get("file") in mod_set]
                    if fe_errs:
                        raise RuntimeError(f"Modified frontend failed syntax/runtime verification: {fe_errs}")
            finally:
                shutil.rmtree(workspace_manager.get_project_root(eph_id, create=False), ignore_errors=True)

        summary_text = str(result.get("summary") or "Applied AI modifications")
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
    if (project_id or settings.RUN_LIVE_BUILD_VALIDATION) and modified_paths:
        target_pid = project_id or f"tmp-edit-{uuid.uuid4().hex[:10]}"
        is_ephemeral = project_id is None
        try:
            dbg = await run_autonomous_debug_loop(
                project_id=target_pid,
                files=validation["files"],
                provider=active_provider,
                spec=spec,
                run_live_build=bool(settings.RUN_LIVE_BUILD_VALIDATION),
                install_deps=False,
                max_iterations=2,
            )
        finally:
            if is_ephemeral:
                shutil.rmtree(workspace_manager.get_project_root(target_pid, create=False), ignore_errors=True)
        if not dbg["success"]:
            raise RuntimeError(f"Fallback modification failed build/runtime verification: {dbg['validation'].get('errors')}")
        validation["files"] = dbg["files"]

    if project_id:
        root = workspace_manager.get_project_root(project_id, create=False)
        if root.exists():
            ctx = proj_memory or build_project_context(project_id, (spec or {}).get("description", ""), validation["files"], spec=spec)
            ctx = record_modification(ctx, instruction, modified_paths, summary)
            save_project_context(root, ctx)
    return validation["files"], modified_paths, summary
