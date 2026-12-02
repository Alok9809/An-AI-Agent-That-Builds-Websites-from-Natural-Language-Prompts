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

IMPORT_STMT_RE = re.compile(
    r"""^\s*import\s+([\s\S]*?)\s+from\s+['"]([^'"]+)['"]|^\s*import\s+['"]([^'"]+)['"]""",
    re.MULTILINE,
)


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


def validate_project_files(files: Dict[str, str]) -> Dict[str, Any]:
    """
    Validates generated project files for:
    - Markdown fence leakage
    - package.json validity & declared dependencies
    - React classic-runtime import compatibility
    - Relative module import resolution & matching default/named exports
    - Unsupported or undeclared external packages
    - Basic brace/paren syntax balance
    - HTML script/XSS safety checks
    """
    cleaned_files: Dict[str, str] = {}
    errors: List[Dict[str, str]] = []
    warnings: List[str] = []

    for path, content in files.items():
        text = strip_code_fences(content) if not path.endswith(".md") else content
        if path.endswith(".jsx") and "import React" not in text and "react" not in text[:160].lower():
            text = "import React from 'react';\n" + text
        cleaned_files[path] = text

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
    else:
        errors.append({"file": "package.json", "error": "Missing package.json"})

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

        for m in IMPORT_STMT_RE.finditer(text):
            clause = m.group(1) or ""
            imp = m.group(2) or m.group(3) or ""
            if not imp:
                continue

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
                if not path.startswith("src/"):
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

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "files": cleaned_files,
    }


async def repair_project_files_async(
    files: Dict[str, str],
    validation_result: Dict[str, Any],
    provider: Optional[BaseAIProvider] = None,
) -> Tuple[Dict[str, str], List[str]]:
    """
    Attempts targeted automatic repair on files with broken imports, missing exports, or syntax errors.
    """
    repaired = dict(validation_result.get("files") or files)
    repair_notes: List[str] = []
    errors = validation_result.get("errors") or []
    if not errors:
        return repaired, repair_notes

    if provider and provider.is_llm:
        by_file: Dict[str, List[str]] = {}
        for err in errors:
            by_file.setdefault(err["file"], []).append(err["error"])

        file_manifest = sorted(repaired.keys())
        for fpath, ferrs in list(by_file.items())[:5]:
            if fpath not in repaired:
                continue
            prompt = (
                f"Fix all errors in `{fpath}`.\n"
                "Errors found:\n- " + "\n- ".join(ferrs) + "\n\n"
                f"Available project files:\n{json.dumps(file_manifest)}\n\n"
                f"Current content of `{fpath}`:\n```\n{repaired[fpath]}\n```\n\n"
                "Return ONLY the complete corrected file source code with no markdown fences."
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

    return repaired, repair_notes
