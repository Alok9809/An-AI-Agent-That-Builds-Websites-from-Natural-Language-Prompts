import ast
import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.services.ai_provider import BaseAIProvider, strip_code_fences

logger = logging.getLogger("forma.code_validator")

SUPPORTED_FRONTEND_PACKAGES = {
    "react",
    "react-dom",
    "react-dom/client",
    "react/jsx-runtime",
    "lucide-react",
    "clsx",
    "tailwind-merge",
    "react-router-dom",
}

REACT_HOOK_NAMES = ("useState", "useEffect", "useMemo", "useCallback", "useRef", "useReducer", "useContext")
REACT_IMPORT_RE = re.compile(r"""^\s*import\s+([^\n;]+?)\s+from\s+['"]react['"]\s*;?""", re.MULTILINE)


def _strip_js_comments_and_strings(code: str) -> str:
    """Masks JS/JSX comments & strings to avoid false-positive hook detection inside text."""
    out = re.sub(r"//[^\n]*", " ", code or "")
    out = re.sub(r"/\*[\s\S]*?\*/", " ", out)
    return out


def _find_missing_react_hooks(code: str) -> List[str]:
    """Returns React hooks invoked bare (not via `React.`) without being imported or locally declared."""
    if not code:
        return []
    imported_from_react: Set[str] = set()
    for m in REACT_IMPORT_RE.finditer(code):
        clause = m.group(1) or ""
        brace_m = re.search(r"\{([^}]+)\}", clause)
        if brace_m:
            for item in brace_m.group(1).split(","):
                local_id = item.strip().split(" as ")[-1].strip()
                if local_id:
                    imported_from_react.add(local_id)

    scrubbed = _strip_js_comments_and_strings(code)
    missing: List[str] = []
    for hook in REACT_HOOK_NAMES:
        if hook in imported_from_react:
            continue
        # Ignore React.useState(...) or local declarations `function useX` / `const useX =`
        if re.search(rf"(?<![.\w$])\b{hook}\s*\(", scrubbed) and not re.search(
            rf"\b(?:function|const|let|var)\s+{hook}\b", scrubbed
        ):
            missing.append(hook)
    return missing


def _repair_missing_react_hook_imports(code: str, missing_hooks: List[str]) -> str:
    """Safely adds missing React hook named imports into the `'react'` import statement."""
    if not missing_hooks:
        return code
    hooks_list = ", ".join(missing_hooks)
    m = REACT_IMPORT_RE.search(code)
    if m:
        clause = (m.group(1) or "").strip()
        brace_m = re.search(r"\{([^}]*)\}", clause)
        if brace_m:
            existing = [x.strip() for x in brace_m.group(1).split(",") if x.strip()]
            merged = ", ".join(list(dict.fromkeys(existing + missing_hooks)))
            new_clause = clause[: brace_m.start()] + f"{{ {merged} }}" + clause[brace_m.end() :]
        elif clause:
            new_clause = f"{clause}, {{ {hooks_list} }}"
        else:
            new_clause = f"React, {{ {hooks_list} }}"
        replacement = f"import {new_clause} from 'react';"
        return code[: m.start()] + replacement + code[m.end() :]
    return f"import React, {{ {hooks_list} }} from 'react';\n" + code

_NODE_BUILTINS = {
    "fs", "path", "crypto", "http", "https", "url", "os", "util", "stream", "events", "assert", "test", "net", "child_process",
}

IMPORT_STMT_RE = re.compile(
    r"""^\s*import\s+([\s\S]*?)\s+from\s+['"]([^'"]+)['"]|^\s*import\s+['"]([^'"]+)['"]""",
    re.MULTILINE,
)
REQUIRE_STMT_RE = re.compile(r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""")

_SCHEMA_FIND_FULL_RE = re.compile(
    r"""\(\s*(?:store\.)?schemas\s*\|\|\s*\[\]\s*\)\s*\.\s*find\(\s*(?:\(\s*[A-Za-z_$][\w$]*\s*\)|[A-Za-z_$][\w$]*)\s*=>\s*[A-Za-z_$][\w$]*\??\.key\s*===?\s*([A-Za-z0-9_$.'"]+)\s*\)\s*(?:\|\|\s*(?:store\.)?schemas\?\.\[0\])?"""
)
_SCHEMA_ARR_METHOD_RE = re.compile(
    r"""\(\s*(?:store\.)?schemas\s*\|\|\s*\[\]\s*\)\s*\.\s*(find|filter|map|some|every|forEach|reduce)\s*\("""
)
_SCHEMA_DIRECT_METHOD_RE = re.compile(
    r"""(?<![A-Za-z0-9_$.])(store\.schemas)\??\.\s*(find|filter|map|some|every|forEach|reduce)\s*\("""
)
_SCHEMA_INDEX0_RE = re.compile(r"""(?<![A-Za-z0-9_$.])store\.schemas\??\.\[0\]""")


def sanitize_runtime_contracts(code: str) -> Tuple[str, List[str]]:
    """
    Repairs common AI runtime contract mismatches in frontend JSX modules,
    especially treating object-map `store.schemas` as an Array via `.find()` or `[0]`.
    `Object.values(objOrArr || {})` works identically for both dictionary maps and arrays.
    """
    if not code or ("schemas" not in code and "records" not in code and "stats" not in code):
        return code, []
    notes: List[str] = []
    updated = code

    def _repl_find(match: re.Match) -> str:
        key_expr = match.group(1).strip()
        notes.append(f"Normalized store.schemas lookup for {key_expr}")
        return (
            f"(store?.getSchema?.({key_expr}) || store?.schemas?.[{key_expr}] "
            f"|| Object.values(store?.schemas || {{}}).find((s) => s?.key === {key_expr}) "
            f"|| Object.values(store?.schemas || {{}})[0])"
        )

    updated = _SCHEMA_FIND_FULL_RE.sub(_repl_find, updated)
    if _SCHEMA_ARR_METHOD_RE.search(updated):
        updated = _SCHEMA_ARR_METHOD_RE.sub(
            r"Object.values(store?.schemas || {}).\1(",
            updated,
        )
        notes.append("Converted (store.schemas || []).<method>() to Object.values(store?.schemas || {})")
    if _SCHEMA_DIRECT_METHOD_RE.search(updated):
        updated = _SCHEMA_DIRECT_METHOD_RE.sub(
            r"Object.values(store?.schemas || {}).\2(",
            updated,
        )
        notes.append("Converted store.schemas.<method>() to Object.values(store?.schemas || {})")
    if _SCHEMA_INDEX0_RE.search(updated):
        updated = _SCHEMA_INDEX0_RE.sub(
            "Object.values(store?.schemas || {})[0]",
            updated,
        )
        notes.append("Converted store.schemas?.[0] to Object.values(store?.schemas || {})[0]")

    # Harden bare `store.getSchema` / `store.schemas` / `store.records` against undefined `store` prop
    if "store" in updated:
        updated = re.sub(
            r"(export\s+default\s+function\s+[A-Za-z0-9_$]+\s*)\(\s*\)",
            r"\1({ store = {} })",
            updated,
        )
        updated = re.sub(
            r"(export\s+default\s+function\s+[A-Za-z0-9_$]+\s*)\(\s*props\s*\)",
            r"\1(props = {})",
            updated,
        )
        updated = re.sub(r"=\s*store\s*;", "= store || {};", updated)
    updated = re.sub(r"\bstore\.getSchema\b", "store?.getSchema", updated)
    updated = re.sub(r"\bstore\.schemas\?\.", "store?.schemas?.", updated)
    updated = re.sub(r"\bstore\.schemas\.", "store?.schemas?.", updated)
    updated = re.sub(r"\bstore\.records\?\.", "store?.records?.", updated)
    updated = re.sub(r"\bstore\.records\.", "store?.records?.", updated)
    updated = re.sub(r"\bstore\.hasPermission\?\.", "store?.hasPermission?.", updated)
    updated = re.sub(r"\bstore\.hasPermission\(", "store?.hasPermission?.(", updated)
    updated = re.sub(r"\bstore\.palette\b", "store?.palette", updated)
    updated = re.sub(r"\b(store\??\.records\??\.[A-Za-z0-9_$]+)\[0\]\.", r"\1?.[0]?.", updated)
    updated = re.sub(r"\b(store\??\.records\[[^\]]+\])\[0\]\.", r"\1?.[0]?.", updated)
    if ".stats" in updated:
        updated = re.sub(
            r"(?<!\?\?\s)\bstore\??\.stats\??\.([A-Za-z0-9_$]+)\b",
            r"(store?.records?.\1?.length ?? store?.stats?.\1 ?? 0)",
            updated,
        )
        notes.append("Normalized store.stats lookup against store.records lengths")
    return updated, notes


def _resolve_relative_path(base_file: str, rel_import: str) -> str:
    base_parts = base_file.split("/")[:-1]
    for part in rel_import.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if base_parts:
                base_parts.pop()
        else:
            base_parts.append(part)
    return "/".join(base_parts)


def _find_matching_file(files: Dict[str, str], candidate: str) -> Optional[str]:
    if candidate in files:
        return candidate
    for ext in [".jsx", ".js", ".tsx", ".ts", ".json", ".css"]:
        if (candidate + ext) in files:
            return candidate + ext
        if f"{candidate}/index{ext}" in files:
            return f"{candidate}/index{ext}"
    return None


def _extract_exports(code: str) -> Tuple[bool, Set[str]]:
    has_default = bool(re.search(r"\bexport\s+default\b", code))
    named: Set[str] = set()
    for m in re.finditer(r"\bexport\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)", code):
        named.add(m.group(1))
    for m in re.finditer(r"\bexport\s*\{([^}]+)\}", code):
        for part in m.group(1).split(","):
            alias = part.strip().split(" as ")[-1].strip()
            if alias:
                named.add(alias)
    return has_default, named


def _parse_import_clause(clause: str) -> Tuple[Optional[str], List[str]]:
    clause = (clause or "").strip()
    if not clause:
        return None, []
    default_name: Optional[str] = None
    named_imports: List[str] = []

    brace_match = re.search(r"\{([^}]+)\}", clause)
    if brace_match:
        for part in brace_match.group(1).split(","):
            item = part.strip().split(" as ")[0].strip()
            if item:
                named_imports.append(item)
        before_brace = clause[: brace_match.start()].strip().rstrip(",").strip()
        if before_brace and "*" not in before_brace:
            default_name = before_brace
    elif "*" not in clause:
        default_name = clause.strip()

    return default_name, named_imports


def _extract_local_import_bindings(clause: str) -> List[str]:
    """Returns local identifiers declared by an ES import clause to catch duplicate declarations."""
    clause = (clause or "").strip()
    if not clause:
        return []
    bindings: List[str] = []
    brace_match = re.search(r"\{([^}]+)\}", clause)
    if brace_match:
        for part in brace_match.group(1).split(","):
            item = part.strip()
            if not item:
                continue
            local_name = item.split(" as ")[-1].strip() if " as " in item else item
            if local_name:
                bindings.append(local_name)
        prefix = clause[: brace_match.start()].strip().rstrip(",").strip()
        if prefix and "*" not in prefix:
            bindings.append(prefix)
    else:
        ns_match = re.match(r"^\*\s+as\s+([A-Za-z0-9_$]+)$", clause)
        if ns_match:
            bindings.append(ns_match.group(1))
        elif "," in clause:
            for seg in clause.split(","):
                seg = seg.strip()
                ns_sub = re.match(r"^\*\s+as\s+([A-Za-z0-9_$]+)$", seg)
                if ns_sub:
                    bindings.append(ns_sub.group(1))
                elif seg and "*" not in seg:
                    bindings.append(seg)
        elif "*" not in clause:
            bindings.append(clause)
    return bindings


def _check_balanced_delimiters(code: str) -> Optional[str]:
    """Structural delimiter balance check ignoring comments, strings, and JSX text apostrophes."""
    brace_depth = 0
    paren_depth = 0
    in_single = False
    in_double = False
    in_backtick = False
    in_line_comment = False
    in_block_comment = False
    escape = False
    i = 0
    n = len(code)

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if escape:
            escape = False
            i += 1
            continue

        if in_single or in_double or in_backtick:
            if ch == "\\":
                escape = True
            elif in_single and ch == "'":
                in_single = False
            elif in_double and ch == '"':
                in_double = False
            elif in_backtick and ch == "`":
                in_backtick = False
            i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            prev_ch = code[i - 1] if i > 0 else ""
            if prev_ch.isalnum():
                i += 1
                continue
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "`":
            in_backtick = True
        elif ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
            if brace_depth < 0:
                return "Unmatched closing brace '}'"
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                return "Unmatched closing parenthesis ')'"
        i += 1

    if brace_depth != 0:
        return f"Unbalanced curly braces (delta={brace_depth})"
    if paren_depth != 0:
        return f"Unbalanced parentheses (delta={paren_depth})"
    return None


def _check_empty_critical_file(path: str, text: str) -> bool:
    is_critical = (
        path.startswith(("src/pages/", "src/hooks/", "src/services/", "src/data/"))
        or path in {"src/App.jsx", "src/main.jsx", "package.json", "index.html", "backend/main.py", "backend/server.js"}
        or (path.startswith("backend/") and path.endswith((".py", ".js")))
    )
    return is_critical and not (text or "").strip()


_HEROICON_OR_FOREIGN_PREFIX_RE = re.compile(
    r"^(?:HiOutline|HiSolid|Hi|FaReg|Fa|MdOutline|Md|AiOutline|AiFill|Ai|Bs|Bi|Ri|Io5|Io|Fi|Tb|Gi|Cg)[A-Z]"
)

_ICON_ALIAS_MAP: Dict[str, str] = {
    "HiOutlineUserGroup": "Users",
    "HiUserGroup": "Users",
    "FaUsers": "Users",
    "MdGroup": "Users",
    "HiOutlineUser": "User",
    "HiUser": "User",
    "FaUser": "User",
    "HiOutlineBuildingOffice": "Building2",
    "HiOutlineBuildingOffice2": "Building2",
    "HiBuildingOffice": "Building2",
    "HiOfficeBuilding": "Building2",
    "HiOutlineChartBar": "BarChart3",
    "HiChartBar": "BarChart3",
    "FaChartBar": "BarChart3",
    "HiSearch": "Search",
    "HiOutlineSearch": "Search",
    "FaSearch": "Search",
    "FiSearch": "Search",
    "HiPlus": "Plus",
    "HiOutlinePlus": "Plus",
    "FaPlus": "Plus",
    "HiPencil": "Edit2",
    "HiOutlinePencil": "Edit2",
    "FaEdit": "Edit2",
    "HiTrash": "Trash2",
    "HiOutlineTrash": "Trash2",
    "FaTrash": "Trash2",
    "HiCalendar": "Calendar",
    "HiOutlineCalendar": "Calendar",
    "FaCalendar": "Calendar",
    "HiCreditCard": "CreditCard",
    "HiOutlineCreditCard": "CreditCard",
    "HiCog": "Settings",
    "HiOutlineCog": "Settings",
    "FaCog": "Settings",
    "HiCheckCircle": "CheckCircle2",
    "HiOutlineCheckCircle": "CheckCircle2",
    "HiExclamationCircle": "AlertCircle",
    "HiOutlineExclamationCircle": "AlertCircle",
    "HiClock": "Clock",
    "HiOutlineClock": "Clock",
    "HiDownload": "Download",
    "HiOutlineDownload": "Download",
    "HiBookOpen": "BookOpen",
    "HiOutlineBookOpen": "BookOpen",
    "HiDocumentText": "FileText",
    "HiOutlineDocumentText": "FileText",
    "HiAcademicCap": "GraduationCap",
    "HiOutlineAcademicCap": "GraduationCap",
    "HiCash": "Banknote",
    "HiOutlineCash": "Banknote",
    "HiCurrencyDollar": "DollarSign",
    "HiOutlineCurrencyDollar": "DollarSign",
    "HiFilter": "Filter",
    "HiOutlineFilter": "Filter",
    "HiRefresh": "RefreshCw",
    "HiOutlineRefresh": "RefreshCw",
    "HiEye": "Eye",
    "HiOutlineEye": "Eye",
    "HiBell": "Bell",
    "HiOutlineBell": "Bell",
    "HiHome": "Home",
    "HiOutlineHome": "Home",
    "HiShieldCheck": "ShieldCheck",
    "HiOutlineShieldCheck": "ShieldCheck",
    "HiX": "X",
    "HiOutlineX": "X",
    "HiCheck": "Check",
    "HiOutlineCheck": "Check",
}


def _map_foreign_icon_to_lucide(icon_name: str) -> str:
    if icon_name in _ICON_ALIAS_MAP:
        return _ICON_ALIAS_MAP[icon_name]
    low = icon_name.lower()
    for kw, target in (
        ("usergroup", "Users"),
        ("users", "Users"),
        ("group", "Users"),
        ("user", "User"),
        ("search", "Search"),
        ("building", "Building2"),
        ("office", "Building2"),
        ("chart", "BarChart3"),
        ("bar", "BarChart3"),
        ("trend", "TrendingUp"),
        ("calendar", "Calendar"),
        ("clock", "Clock"),
        ("creditcard", "CreditCard"),
        ("currency", "DollarSign"),
        ("dollar", "DollarSign"),
        ("cash", "Banknote"),
        ("money", "Banknote"),
        ("plus", "Plus"),
        ("add", "Plus"),
        ("trash", "Trash2"),
        ("delete", "Trash2"),
        ("pencil", "Edit2"),
        ("edit", "Edit2"),
        ("book", "BookOpen"),
        ("document", "FileText"),
        ("file", "FileText"),
        ("cog", "Settings"),
        ("setting", "Settings"),
        ("filter", "Filter"),
        ("download", "Download"),
        ("refresh", "RefreshCw"),
        ("shield", "ShieldCheck"),
        ("bell", "Bell"),
        ("mail", "Mail"),
        ("lock", "Lock"),
        ("home", "Home"),
        ("eye", "Eye"),
        ("check", "CheckCircle2"),
        ("alert", "AlertCircle"),
        ("warning", "AlertCircle"),
        ("academic", "GraduationCap"),
        ("graduation", "GraduationCap"),
    ):
        if kw in low:
            return target
    return "Layers"


def _repair_invalid_lucide_icons(text: str) -> tuple[str, List[str]]:
    """Detects Heroicons/FontAwesome/Material names imported from lucide-react and maps them to valid Lucide icons."""
    warnings: List[str] = []
    replacements: Dict[str, str] = {}
    lucide_import_re = re.compile(r"""import\s*\{([^}]+)\}\s*from\s*['"]lucide-react['"]\s*;?""")

    def _clean_import(match: re.Match) -> str:
        raw_items = [p.strip() for p in match.group(1).split(",") if p.strip()]
        seen: List[str] = []
        for item in raw_items:
            parts = [s.strip() for s in re.split(r"\s+as\s+", item)]
            orig = parts[0]
            alias = parts[1] if len(parts) > 1 else None
            if _HEROICON_OR_FOREIGN_PREFIX_RE.match(orig):
                mapped = _map_foreign_icon_to_lucide(orig)
                warnings.append(f"Auto-mapped non-Lucide icon '{orig}' -> '{mapped}' in lucide-react import")
                if alias:
                    entry = f"{mapped} as {alias}"
                else:
                    replacements[orig] = mapped
                    entry = mapped
            else:
                entry = item
            if entry not in seen:
                seen.append(entry)
        return f"import {{ {', '.join(seen)} }} from 'lucide-react';"

    updated = lucide_import_re.sub(_clean_import, text)
    for bad_name, good_name in replacements.items():
        updated = re.sub(rf"\b{re.escape(bad_name)}\b", good_name, updated)
    return updated, warnings


def validate_project_files(
    files: Dict[str, str],
    plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Executes Level 1 (structural & manifest contracts) and Level 2 (syntax, imports, exports, dependencies):
    - Required files exist & zero duplicate planned paths
    - No circular or missing architecture dependencies
    - Expected default/named exports match ArchitecturePlan contracts
    - Markdown fence leakage, brace/paren balance, duplicate import bindings
    - Python AST parsing & relative JS import resolution
    """
    cleaned_files: Dict[str, str] = {}
    errors: List[Dict[str, str]] = []
    warnings: List[str] = []

    for path, content in files.items():
        text = strip_code_fences(content) if not path.endswith(".md") else content
        if path.endswith(".jsx") and "import React" not in text and "react" not in text[:160].lower():
            text = "import React from 'react';\n" + text
        if path.endswith((".jsx", ".tsx", ".js")):
            text, icon_warnings = _repair_invalid_lucide_icons(text)
            if icon_warnings:
                warnings.extend(f"{path}: {w}" for w in icon_warnings)
            if path.startswith("src/"):
                text, contract_notes = sanitize_runtime_contracts(text)
                if contract_notes:
                    warnings.extend(f"{path}: {n}" for n in contract_notes)
        if _check_empty_critical_file(path, text):
            errors.append({"file": path, "error": f"Level 1 Structural Error: critical file '{path}' is empty"})
        cleaned_files[path] = text

    has_react_files = any(k.endswith((".jsx", ".tsx")) for k in cleaned_files) or any(k.startswith("src/") for k in cleaned_files)

    declared_deps: Set[str] = set()
    if "package.json" in cleaned_files:
        try:
            pkg = json.loads(cleaned_files["package.json"])
            if not isinstance(pkg, dict) or "dependencies" not in pkg:
                errors.append({"file": "package.json", "error": "package.json missing dependencies object"})
            else:
                declared_deps.update(pkg.get("dependencies", {}).keys())
                declared_deps.update(pkg.get("devDependencies", {}).keys())
        except json.JSONDecodeError as exc:
            errors.append({"file": "package.json", "error": f"Invalid JSON: {exc}"})
    elif has_react_files:
        errors.append({"file": "package.json", "error": "Missing package.json"})

    backend_declared_deps: Set[str] = set()
    backend_is_esm = False
    if "backend/package.json" in cleaned_files:
        try:
            bpkg = json.loads(cleaned_files["backend/package.json"])
            if not isinstance(bpkg, dict):
                errors.append({"file": "backend/package.json", "error": "backend/package.json must be a JSON object"})
            else:
                backend_is_esm = str(bpkg.get("type", "")).lower() == "module"
                backend_declared_deps.update((bpkg.get("dependencies") or {}).keys())
                backend_declared_deps.update((bpkg.get("devDependencies") or {}).keys())
        except json.JSONDecodeError as exc:
            errors.append({"file": "backend/package.json", "error": f"Invalid JSON in backend/package.json: {exc}"})

    # Level 2 Python syntax AST validation
    for py_path, py_text in cleaned_files.items():
        if py_path.endswith(".py"):
            try:
                ast.parse(py_text, filename=py_path)
            except SyntaxError as exc:
                errors.append({"file": py_path, "error": f"Python syntax error at line {exc.lineno}: {exc.msg}"})

    if "src/App.jsx" not in cleaned_files and "src/App.js" not in cleaned_files and "index.html" not in cleaned_files:
        errors.append({"file": "src/App.jsx", "error": "Missing root application entrypoint src/App.jsx"})

    # Validate HTML safety
    if "index.html" in cleaned_files:
        idx_html = cleaned_files["index.html"]
        if "<script>alert(" in idx_html.lower() or "onerror=" in idx_html.lower():
            errors.append({"file": "index.html", "error": "Unsafe inline script detected in index.html"})

    # Pre-index exports per JS/JSX module
    exports_index: Dict[str, Tuple[bool, Set[str]]] = {}
    for path, text in cleaned_files.items():
        if path.endswith((".js", ".jsx", ".ts", ".tsx")):
            exports_index[path] = _extract_exports(text)

    # Check syntax, imports, exports, and dependencies
    for path, text in cleaned_files.items():
        if not path.endswith((".js", ".jsx", ".ts", ".tsx")):
            continue

        balance_err = _check_balanced_delimiters(text)
        if balance_err:
            errors.append({"file": path, "error": balance_err})

        if re.search(r"^\s*def\s+[a-zA-Z_]+\s*\(", text, re.MULTILINE):
            errors.append({"file": path, "error": "Python syntax leaked into JavaScript/JSX file"})

        if path.startswith("src/pages/") or path.startswith("src/components/"):
            has_def, _ = exports_index.get(path, (False, set()))
            if not has_def:
                errors.append({"file": path, "error": f"{path} must include an `export default` component"})

        if path.startswith("src/") and not path.endswith(".d.ts"):
            missing_hooks = _find_missing_react_hooks(text)
            for hook in missing_hooks:
                errors.append({
                    "file": path,
                    "error": f"Uses React hook '{hook}' without importing it from 'react'",
                })
            if re.search(r"(?:store\.schemas|\(\s*schemas\s*\|\|\s*\[\]\s*\))\??\s*\.\s*(?:find|filter|map|some|every|forEach|reduce)\s*\(", text):
                errors.append({
                    "file": path,
                    "error": "store.schemas is an object dictionary keyed by entity, not an array; use store.getSchema?.(entityKey) or store.schemas?.[entityKey] or Object.values(store.schemas || {}).",
                })

        if path.startswith("backend/") and backend_is_esm:
            stripped_js = _strip_js_comments_and_strings(text)
            if REQUIRE_STMT_RE.search(text) or re.search(r"\bmodule\.exports\b", stripped_js) or re.search(r"\bexports\.[A-Za-z_]", stripped_js):
                errors.append({
                    "file": path,
                    "error": f"{path}: backend/package.json configures \"type\": \"module\" (ESM); CommonJS require()/module.exports is invalid — use ES import/export syntax.",
                })
            if path.startswith("backend/tests/") and re.search(r"\bt\.request\s*\(", stripped_js):
                errors.append({
                    "file": path,
                    "error": f"{path}: node:test TestContext has no `t.request()` helper; call `app.listen(0)` and `fetch(...)` instead.",
                })

        for req_m in REQUIRE_STMT_RE.finditer(text):
            req_imp = req_m.group(1) or ""
            if not req_imp:
                continue
            if req_imp.startswith("."):
                resolved = _resolve_relative_path(path, req_imp)
                target = _find_matching_file(cleaned_files, resolved)
                if not target:
                    errors.append({
                        "file": path,
                        "error": f"Unresolved relative require '{req_imp}' (resolved to '{resolved}')",
                    })
            else:
                pkg_root = req_imp.split("/")[0] if not req_imp.startswith("@") else "/".join(req_imp.split("/")[:2])
                if path.startswith("backend/"):
                    if not req_imp.startswith("node:") and pkg_root not in _NODE_BUILTINS:
                        if backend_declared_deps and pkg_root not in backend_declared_deps:
                            errors.append({
                                "file": path,
                                "error": f"Backend file requires '{pkg_root}' missing from backend/package.json",
                            })

        seen_import_bindings: Set[str] = set()
        for m in IMPORT_STMT_RE.finditer(text):
            clause = m.group(1) or ""
            imp = m.group(2) or m.group(3) or ""
            if not imp:
                continue

            for local_sym in _extract_local_import_bindings(clause):
                if local_sym in seen_import_bindings:
                    errors.append({
                        "file": path,
                        "error": f"Identifier '{local_sym}' has already been declared (duplicate import)",
                    })
                else:
                    seen_import_bindings.add(local_sym)

            if imp.startswith("."):
                resolved = _resolve_relative_path(path, imp)
                target = _find_matching_file(cleaned_files, resolved)
                if not target:
                    errors.append({
                        "file": path,
                        "error": f"Unresolved relative import '{imp}' (resolved to '{resolved}')",
                    })
                    continue
                if target in exports_index:
                    default_name, named_imports = _parse_import_clause(clause)
                    has_def, named_exports = exports_index[target]
                    if default_name and not has_def:
                        errors.append({
                            "file": path,
                            "error": f"Imports default '{default_name}' from '{target}', which has no default export",
                        })
                    for sym in named_imports:
                        if sym not in named_exports:
                            errors.append({
                                "file": path,
                                "error": f"Imports named symbol '{sym}' from '{target}', which does not export it",
                            })
            else:
                pkg_root = imp.split("/")[0] if not imp.startswith("@") else "/".join(imp.split("/")[:2])
                if path.startswith("backend/"):
                    if not imp.startswith("node:") and pkg_root not in _NODE_BUILTINS:
                        if backend_declared_deps and pkg_root not in backend_declared_deps:
                            errors.append({
                                "file": path,
                                "error": f"Backend file imports '{pkg_root}' missing from backend/package.json",
                            })
                elif not path.startswith("src/"):
                    if declared_deps and pkg_root not in declared_deps:
                        errors.append({
                            "file": path,
                            "error": f"Config/root file imports '{pkg_root}' missing from package.json",
                        })
                elif imp not in SUPPORTED_FRONTEND_PACKAGES and pkg_root not in SUPPORTED_FRONTEND_PACKAGES:
                    errors.append({
                        "file": path,
                        "error": f"Unsupported/unbundled external package '{imp}'. Use supported libraries (react, lucide-react, clsx, tailwind-merge).",
                    })
                elif declared_deps and pkg_root not in declared_deps and pkg_root not in {"react", "react-dom", "react-router-dom"}:
                    warnings.append(f"{path} imports '{pkg_root}' which is not listed in package.json dependencies.")

    # Level 1 & Level 2 Architecture Manifest Contract Verification (when plan provided)
    if plan and isinstance(plan, dict):
        dep_health = plan.get("dependency_health") or {}
        for dup in dep_health.get("duplicate_paths") or []:
            errors.append({"file": dup, "error": f"Duplicate planned path detected in architecture manifest: '{dup}'"})
        for mdep in dep_health.get("missing_dependencies") or []:
            warnings.append(f"Architecture manifest references missing dependency {mdep.get('missing_dependency')} from {mdep.get('file')}")
        for cyc in dep_health.get("circular_dependencies") or []:
            errors.append({"file": cyc, "error": f"Circular dependency detected involving '{cyc}'"})

        for pf in plan.get("planned_files") or []:
            pf_path = pf.get("path") if isinstance(pf, dict) else getattr(pf, "path", "")
            pf_layer = pf.get("layer") if isinstance(pf, dict) else getattr(pf, "layer", "")
            pf_exports = (pf.get("exports") if isinstance(pf, dict) else getattr(pf, "exports", [])) or []
            if not pf_path:
                continue
            if pf_path not in cleaned_files and pf_layer in {"config", "data", "hook", "page", "entry", "backend"}:
                errors.append({"file": pf_path, "error": f"Level 1 Missing File: planned '{pf_path}' was not generated"})
                continue
            if pf_path in exports_index and pf_exports:
                has_def, named_exports = exports_index[pf_path]
                for exp in pf_exports:
                    exp_s = str(exp).strip()
                    if exp_s.startswith("default "):
                        if not has_def:
                            errors.append({"file": pf_path, "error": f"Contract mismatch: '{pf_path}' must export default component ({exp_s})"})
                    elif exp_s and exp_s not in named_exports:
                        warnings.append(f"Contract export '{exp_s}' not explicitly matched in {pf_path}")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "files": cleaned_files,
        "levels": {
            "level_1_structural": not any("Missing" in e.get("error", "") or "empty" in e.get("error", "").lower() or "Duplicate planned" in e.get("error", "") for e in errors),
            "level_2_static_code": len(errors) == 0,
        },
    }


async def repair_project_files_async(
    files: Dict[str, str],
    validation_result: Dict[str, Any],
    provider: Optional[BaseAIProvider] = None,
    allow_llm: bool = True,
) -> Tuple[Dict[str, str], List[str]]:
    """
    Attempts targeted automatic repair on files with broken imports, missing exports, or syntax errors.
    """
    repaired = dict(validation_result.get("files") or files)
    repair_notes: List[str] = []
    errors = validation_result.get("errors") or []
    if not errors:
        return repaired, repair_notes

    # First deterministically fix missing React hook imports (e.g. `useState is not defined`)
    for path, content in list(repaired.items()):
        if path.endswith((".jsx", ".tsx", ".js", ".ts")) and not path.startswith("backend/"):
            missing_hooks = _find_missing_react_hooks(content)
            if missing_hooks:
                repaired[path] = _repair_missing_react_hook_imports(content, missing_hooks)
                repair_notes.append(f"Added React hook import(s) ({', '.join(missing_hooks)}) to {path}")

    # Re-evaluate remaining errors after deterministic hook & contract repair
    remaining_check = validate_project_files(repaired)
    repaired = remaining_check["files"]
    errors = remaining_check.get("errors") or []
    if not errors:
        return repaired, repair_notes

    if allow_llm and provider and provider.is_llm:
        by_file: Dict[str, List[str]] = {}
        for err in errors:
            by_file.setdefault(err["file"], []).append(err["error"])

        exports_map: Dict[str, Dict[str, Any]] = {}
        for fpath, text in repaired.items():
            if fpath.endswith((".js", ".jsx", ".ts", ".tsx")):
                has_def, named_exps = _extract_exports(text)
                exports_map[fpath] = {"has_default": has_def, "named_exports": sorted(named_exps)}

        file_manifest = sorted(repaired.keys())
        for fpath, ferrs in list(by_file.items())[:5]:
            if fpath not in repaired:
                continue
            relevant_targets = {
                t: exports_map[t]
                for t in exports_map
                if any(t in err for err in ferrs)
            }
            prompt = (
                f"Fix all errors in `{fpath}`.\n"
                "Errors found:\n- " + "\n- ".join(ferrs) + "\n\n"
                + (f"Actual exports of referenced modules:\n{json.dumps(relevant_targets, indent=2)}\n\n" if relevant_targets else "")
                + f"Available project files:\n{json.dumps(file_manifest)}\n\n"
                + f"Current content of `{fpath}`:\n```\n{repaired[fpath]}\n```\n\n"
                + "Return ONLY the complete corrected file source code with no markdown fences."
            )
            try:
                fixed_code = await provider.generate(
                    prompt=prompt,
                    system_prompt="You are a senior React/Vite debugger. Output only valid, complete corrected source code.",
                    temperature=0.1,
                )
                fixed_clean = strip_code_fences(fixed_code)
                if fixed_clean.strip():
                    repaired[fpath] = fixed_clean
                    repair_notes.append(f"LLM repaired {fpath}")
            except Exception as exc:
                logger.warning("Auto-repair failed for %s: %s", fpath, exc)

    # Structural export-contract alignment when health.test.js expects createApp from server.js
    if "backend/server.js" in repaired and "backend/tests/health.test.js" in repaired:
        server_code = repaired["backend/server.js"]
        test_code = repaired["backend/tests/health.test.js"]
        has_def_srv, named_srv = _extract_exports(server_code)
        if "createApp" in test_code and "createApp" not in named_srv:
            if re.search(r"\b(?:const|let|var)\s+app\b", server_code):
                repaired["backend/server.js"] = (
                    server_code.rstrip() + "\n\nexport function createApp() {\n  return app;\n}\n"
                )
                repair_notes.append("Added createApp() export wrapper to backend/server.js")
            elif has_def_srv:
                repaired["backend/tests/health.test.js"] = test_code.replace(
                    "import { createApp } from '../server.js';",
                    "import app from '../server.js';\nconst createApp = () => app;",
                )
                repair_notes.append("Aligned backend/tests/health.test.js import to backend/server.js default export")

    return repaired, repair_notes
