import heapq
import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.schemas.generation import ArchitecturePlan, PlannedFileSpec, VALID_FILE_LAYERS, VALID_LAYOUT_STYLES
from app.services.ai_provider import BaseAIProvider, get_ai_provider
from app.services.prompt_analyzer import normalize_layout_style

logger = logging.getLogger("forma.architecture_planner")

LAYER_PRIORITY: Dict[str, int] = {
    "config": 0,
    "style": 1,
    "data": 2,
    "service": 3,
    "hook": 4,
    "component": 5,
    "page": 6,
    "entry": 7,
    "backend": 8,
    "test": 9,
    "startup": 10,
    "docs": 11,
}

LAYER_ALIASES: Dict[str, str] = {
    "database": "backend",
    "db": "backend",
    "model": "backend",
    "models": "backend",
    "schema": "backend",
    "schemas": "backend",
    "route": "backend",
    "routes": "backend",
    "router": "backend",
    "controller": "backend",
    "controllers": "backend",
    "middleware": "backend",
    "auth": "backend",
    "server": "backend",
    "api": "backend",
    "core": "config",
    "infra": "config",
    "infrastructure": "config",
    "ui": "component",
    "components": "component",
    "widget": "component",
    "widgets": "component",
    "layout": "component",
    "view": "page",
    "views": "page",
    "screen": "page",
    "screens": "page",
    "pages": "page",
    "hooks": "hook",
    "services": "service",
    "store": "hook",
    "state": "hook",
    "styles": "style",
    "css": "style",
    "tests": "test",
    "doc": "docs",
    "documentation": "docs",
    "script": "startup",
    "scripts": "startup",
}


def normalize_planned_file_layer(raw_layer: Any, file_path: str = "") -> str:
    """Normalizes LLM-emitted layer names (e.g. 'frontend', 'database', 'server') to valid ArchitecturePlan layers."""
    p = str(file_path or "").replace("\\", "/").strip().lower()
    tok = re.sub(r"[^a-z0-9]+", "_", str(raw_layer or "").strip().lower()).strip("_")

    if tok in VALID_FILE_LAYERS:
        return tok

    # Path-driven disambiguation takes precedence for generic words like "frontend" or "app"
    if p.startswith("backend/tests/") or p.startswith("tests/") or "/tests/" in p or ".test." in p or ".spec." in p:
        return "test"
    if p.startswith("backend/"):
        return "backend"
    if p.startswith("src/pages/"):
        return "page"
    if p.startswith("src/components/"):
        return "component"
    if p.startswith("src/hooks/"):
        return "hook"
    if p.startswith("src/services/"):
        return "service"
    if p.startswith("src/data/"):
        return "data"
    if p.endswith(".css"):
        return "style"
    if p in {"src/app.jsx", "src/app.js", "src/main.jsx", "src/main.js", "index.html", "app.js"}:
        return "entry"
    if p in {"package.json", "vite.config.js", "tsconfig.json"} or p.endswith(".config.js"):
        return "config"
    if p.startswith("readme") or p.endswith(".md"):
        return "docs"
    if p in {"start.sh", "start.bat"}:
        return "startup"

    if tok in LAYER_ALIASES:
        return LAYER_ALIASES[tok]
    if tok in {"frontend", "client", "web"}:
        return "component"
    return "component"

ARCHITECTURE_PLANNER_SYSTEM_PROMPT = """You are a Principal Software Architect inside FORMA.
Given a ProjectSpecification JSON, return ONE compact JSON object matching ArchitecturePlan schema:
project_name, slug, layout_shell ("sidebar_workspace" or "topbar_storefront" or "hybrid_portal" or "editorial_showcase"),
frontend_stack ("react-vite" or "html-js"), backend_stack ("node-express" or "fastapi" or "none"),
database_type ("mongodb" or "postgresql" or "mysql" or "sqlite" or "none"), include_backend (bool),
directories ([string]),
planned_files ([{path, layer, purpose, depends_on, exports, required_imports, related_entities, related_apis}]),
shared_state_design, api_integration_notes.
STRICT LAYER RULE: `layer` on every planned_files item MUST be EXACTLY ONE OF:
"config" | "style" | "data" | "service" | "hook" | "component" | "page" | "entry" | "backend" | "startup" | "test" | "docs".
NEVER use "frontend", "database", "server", "api", "ui", or "models" as `layer`.
Use ONLY react, react-dom, react-router-dom, lucide-react, clsx, tailwind-merge on frontend;
honor `backend_stack` and `database_type` strictly; omit `backend/` when include_backend is false.
Never include duplicate paths or circular dependencies in depends_on. Return ONLY raw JSON."""


def _pascal_case(name: str) -> str:
    parts = re.split(r"[^a-zA-Z0-9]+", name or "Module")
    cleaned = "".join(p[:1].upper() + p[1:] for p in parts if p)
    return cleaned or "Module"


def resolve_dependency_order(planned_files: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Deduplicates planned files, checks missing or circular dependencies,
    and performs Kahn topological sorting prioritized by architectural layer.
    """
    deduped_map: Dict[str, Dict[str, Any]] = {}
    duplicate_paths: List[str] = []

    for idx, raw_item in enumerate(planned_files or []):
        item = raw_item.model_dump() if hasattr(raw_item, "model_dump") else dict(raw_item)
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        if path in deduped_map:
            duplicate_paths.append(path)
            existing = deduped_map[path]
            for list_key in ("depends_on", "exports", "required_imports", "related_entities", "related_apis"):
                merged = list(dict.fromkeys((existing.get(list_key) or []) + (item.get(list_key) or [])))
                existing[list_key] = merged
            continue
        item["layer"] = normalize_planned_file_layer(item.get("layer"), path)
        item["depends_on"] = list(dict.fromkeys(d for d in (item.get("depends_on") or []) if d and d != path))
        item["exports"] = list(dict.fromkeys(item.get("exports") or []))
        item["required_imports"] = list(dict.fromkeys(item.get("required_imports") or []))
        item["related_entities"] = list(dict.fromkeys(item.get("related_entities") or []))
        item["related_apis"] = list(dict.fromkeys(item.get("related_apis") or []))
        item["_orig_idx"] = idx
        deduped_map[path] = item

    known_paths: Set[str] = set(deduped_map.keys())
    missing_dependencies: List[Dict[str, str]] = []
    in_degree: Dict[str, int] = {p: 0 for p in known_paths}
    dependents: Dict[str, List[str]] = {p: [] for p in known_paths}

    for path, item in deduped_map.items():
        valid_deps: List[str] = []
        for dep in item.get("depends_on") or []:
            if dep not in known_paths:
                missing_dependencies.append({"file": path, "missing_dependency": dep})
            else:
                valid_deps.append(dep)
                dependents[dep].append(path)
                in_degree[path] += 1
        item["depends_on"] = valid_deps

    heap: List[Tuple[int, int, str]] = []
    for path, deg in in_degree.items():
        if deg == 0:
            item = deduped_map[path]
            heapq.heappush(heap, (LAYER_PRIORITY.get(item["layer"], 5), item["_orig_idx"], path))

    ordered_paths: List[str] = []
    while heap:
        _, _, cur = heapq.heappop(heap)
        ordered_paths.append(cur)
        for nxt in dependents[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                item = deduped_map[nxt]
                heapq.heappush(heap, (LAYER_PRIORITY.get(item["layer"], 5), item["_orig_idx"], nxt))

    cyclic_paths = [p for p in known_paths if p not in set(ordered_paths)]
    circular_dependencies: List[str] = []
    if cyclic_paths:
        # Break cycles deterministically by remaining layer priority so execution order stays total
        remaining = sorted(
            cyclic_paths,
            key=lambda p: (LAYER_PRIORITY.get(deduped_map[p]["layer"], 5), deduped_map[p]["_orig_idx"]),
        )
        circular_dependencies = list(remaining)
        ordered_paths.extend(remaining)

    ordered_items: List[Dict[str, Any]] = []
    for path in ordered_paths:
        item = dict(deduped_map[path])
        item.pop("_orig_idx", None)
        ordered_items.append(item)

    report = {
        "valid": len(duplicate_paths) == 0 and len(missing_dependencies) == 0 and len(circular_dependencies) == 0,
        "duplicate_paths": duplicate_paths,
        "missing_dependencies": missing_dependencies,
        "circular_dependencies": circular_dependencies,
        "resolved_order": ordered_paths,
    }
    return ordered_items, report


def build_deterministic_architecture_plan(spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Generic multi-stack dependency-aware structural planner derived strictly from ProjectSpecification
    (supports React+Vite or HTML/CSS/JS frontend, Node/Express or FastAPI or no backend,
    and MongoDB/PostgreSQL/MySQL/SQLite databases).
    """
    brand = spec.get("brand_name") or spec.get("project_name") or "FORMA App"
    slug = spec.get("slug") or "forma-app"
    ui_prefs = spec.get("ui_preferences") or {}
    layout_shell = normalize_layout_style(
        ui_prefs.get("layout_style"),
        application_category=spec.get("application_category", ""),
        default_layout="sidebar_workspace",
    )
    pages = spec.get("pages") or []
    entities = spec.get("entities") or []
    auth_req = spec.get("auth_requirements") or {}
    frontend_stack = spec.get("frontend_stack") or "react-vite"
    backend_stack = spec.get("backend_stack") or ("fastapi" if spec.get("needs_backend_scaffolding", True) else "none")
    database_type = spec.get("database_type") or ("mongodb" if backend_stack != "none" else "none")
    include_backend = bool(
        backend_stack != "none"
        and spec.get("needs_backend_scaffolding", True)
        and (spec.get("api_requirements") or spec.get("database_requirements") or entities)
    )
    if not include_backend:
        backend_stack = "none"
        database_type = "none"

    entity_names = [str(e.get("name")) for e in entities if e.get("name")]
    all_api_contracts = [dict(ep) if isinstance(ep, dict) else ep.model_dump() for ep in (spec.get("api_requirements") or [])]
    all_api_paths = [f"{a.get('method', 'GET')} {a.get('path', '')}" for a in all_api_contracts if a.get("path")]

    if frontend_stack == "html-js":
        planned: List[PlannedFileSpec] = [
            PlannedFileSpec(
                path="index.html",
                layer="entry",
                purpose=f"Responsive HTML5 storefront/landing page for {brand}",
                required_imports=["styles.css", "app.js"],
                related_entities=entity_names,
            ),
            PlannedFileSpec(
                path="styles.css",
                layer="style",
                purpose="Responsive layout, design tokens, and interactive component styles",
            ),
            PlannedFileSpec(
                path="app.js",
                layer="entry",
                purpose="Navigation, form validation, filters, and interactive UI state",
                depends_on=["index.html", "styles.css"],
                related_entities=entity_names,
                related_apis=all_api_paths[:10] if include_backend else [],
            ),
        ]
    else:
        planned = [
            PlannedFileSpec(
                path="package.json",
                layer="config",
                purpose="NPM dependencies and Vite build scripts",
            ),
            PlannedFileSpec(
                path="vite.config.js",
                layer="config",
                purpose="Vite React plugin configuration and /api backend dev proxy",
                depends_on=["package.json"],
            ),
            PlannedFileSpec(
                path="index.html",
                layer="entry",
                purpose=f"HTML entrypoint loading fonts and root mount for {brand}",
            ),
            PlannedFileSpec(
                path="src/index.css",
                layer="style",
                purpose="Tailwind CSS setup and CSS custom design tokens",
            ),
            PlannedFileSpec(
                path="src/data/seedData.js",
                layer="data",
                purpose="Application spec, role definitions, entity schemas, and initial seed records",
                exports=["APP_SPEC", "ROLES", "ENTITY_SCHEMAS", "SEED_RECORDS"],
                related_entities=entity_names,
            ),
            PlannedFileSpec(
                path="src/services/apiClient.js",
                layer="service",
                purpose="API client integrating with backend REST & auth routes with sessionStorage token handling and offline fallback",
                depends_on=["src/data/seedData.js"],
                exports=["apiClient", "BACKEND_CONFIG_STATUS"],
                required_imports=["./../data/seedData.js"],
                related_entities=entity_names,
                related_apis=all_api_paths[:16],
            ),
            PlannedFileSpec(
                path="src/hooks/useAppStore.js",
                layer="hook",
                purpose="Central state store managing CRUD, workflows, role switching, auth session, loading/error states, and notifications",
                depends_on=["src/data/seedData.js", "src/services/apiClient.js"],
                exports=["useAppStore"],
                required_imports=["react", "../data/seedData.js", "../services/apiClient.js"],
                related_entities=entity_names,
                related_apis=all_api_paths[:16],
            ),
            PlannedFileSpec(
                path="src/components/AppShell.jsx",
                layer="component",
                purpose=f"Responsive {layout_shell} navigation shell, role switcher, and backend status banner",
                depends_on=["src/hooks/useAppStore.js"],
                exports=["default AppShell"],
                required_imports=["react", "lucide-react"],
            ),
            PlannedFileSpec(
                path="src/components/DataTable.jsx",
                layer="component",
                purpose="Searchable, filterable, sortable, paginated CRUD table with workflow status controls",
                depends_on=["src/data/seedData.js"],
                exports=["default DataTable"],
                required_imports=["react", "lucide-react"],
            ),
            PlannedFileSpec(
                path="src/components/EntityFormModal.jsx",
                layer="component",
                purpose="Schema-driven validated create/edit modal form",
                depends_on=["src/data/seedData.js"],
                exports=["default EntityFormModal"],
                required_imports=["react", "lucide-react"],
            ),
            PlannedFileSpec(
                path="src/components/AuthModal.jsx",
                layer="component",
                purpose="Authentication & role-switch modal",
                depends_on=["src/hooks/useAppStore.js"],
                exports=["default AuthModal"],
                required_imports=["react", "lucide-react"],
            ),
        ]

        page_paths: List[str] = []
        for pg in pages:
            comp_name = f"{_pascal_case(pg.get('name', 'Overview'))}Page"
            fpath = f"src/pages/{comp_name}.jsx"
            if fpath not in page_paths:
                page_paths.append(fpath)
                pg_entities = list(pg.get("entities_used") or entity_names[:2])
                pg_apis = [
                    a
                    for a in all_api_paths
                    if any(ent.lower() in a.lower() for ent in pg_entities)
                ][:6]
                planned.append(
                    PlannedFileSpec(
                        path=fpath,
                        layer="page",
                        purpose=pg.get("purpose") or f"Interactive workspace for {pg.get('name')}",
                        depends_on=[
                            "src/components/DataTable.jsx",
                            "src/components/EntityFormModal.jsx",
                            "src/data/seedData.js",
                            "src/hooks/useAppStore.js",
                        ],
                        exports=[f"default {comp_name}"],
                        required_imports=["react", "lucide-react"],
                        related_entities=pg_entities,
                        related_apis=pg_apis,
                    )
                )

        planned.extend([
            PlannedFileSpec(
                path="src/App.jsx",
                layer="entry",
                purpose="Root router, store provider, role access guards, and navigation across all planned pages",
                depends_on=[
                    "src/hooks/useAppStore.js",
                    "src/components/AppShell.jsx",
                    "src/components/AuthModal.jsx",
                ]
                + page_paths,
                exports=["default App"],
                required_imports=["react", "./hooks/useAppStore.js", "./components/AppShell.jsx", "./components/AuthModal.jsx"],
                related_entities=entity_names,
            ),
            PlannedFileSpec(
                path="src/main.jsx",
                layer="entry",
                purpose="React 19 root mount",
                depends_on=["src/App.jsx", "src/index.css"],
                required_imports=["react", "react-dom/client", "./App.jsx", "./index.css"],
            ),
        ])

    if include_backend:
        if backend_stack == "node-express":
            planned.extend([
                PlannedFileSpec(
                    path="backend/package.json",
                    layer="backend",
                    purpose=f"Node.js + Express + {database_type} dependencies and test scripts",
                ),
                PlannedFileSpec(
                    path="backend/.env.example",
                    layer="backend",
                    purpose="Express server, database URI, and JWT configuration template",
                ),
                PlannedFileSpec(
                    path="backend/src/config/db.js",
                    layer="backend",
                    purpose=f"Database connector ({database_type}) with explicit health status and transactional/query helpers",
                    depends_on=["backend/package.json"],
                    exports=["connectDatabase", "getDbStatus", "getStore"],
                    required_imports=["crypto"],
                    related_entities=entity_names,
                ),
                PlannedFileSpec(
                    path="backend/src/models/schemas.js",
                    layer="backend",
                    purpose="Entity field validation, relationships, and schema definitions derived from ProjectSpecification",
                    depends_on=["backend/package.json"],
                    exports=["ENTITY_SCHEMAS", "validateEntityPayload"],
                    related_entities=entity_names,
                ),
            ])
            if auth_req.get("enabled", True):
                planned.append(
                    PlannedFileSpec(
                        path="backend/src/middleware/auth.js",
                        layer="backend",
                        purpose="JWT/HMAC token verification, password hashing, and server-side RBAC middleware",
                        depends_on=["backend/src/config/db.js"],
                        exports=["requireAuth", "requireRoles", "createAuthRouter"],
                        required_imports=["express", "crypto"],
                        related_apis=["POST /api/auth/login", "POST /api/auth/register", "GET /api/auth/me"],
                    )
                )
            route_deps = ["backend/src/models/schemas.js", "backend/src/config/db.js"]
            if auth_req.get("enabled", True):
                route_deps.append("backend/src/middleware/auth.js")
            planned.extend([
                PlannedFileSpec(
                    path="backend/src/routes/api.js",
                    layer="backend",
                    purpose="REST CRUD + search/filter/pagination + ownership/RBAC endpoints for all domain entities",
                    depends_on=route_deps,
                    exports=["createApiRouter"],
                    required_imports=["express", "../config/db.js", "../models/schemas.js"],
                    related_entities=entity_names,
                    related_apis=all_api_paths[:20],
                ),
                PlannedFileSpec(
                    path="backend/server.js",
                    layer="backend",
                    purpose="Express HTTP server entrypoint mounting CORS, security headers, /health, auth, and domain routers",
                    depends_on=["backend/src/routes/api.js", "backend/src/config/db.js"]
                    + (["backend/src/middleware/auth.js"] if auth_req.get("enabled", True) else []),
                    exports=["createApp", "app"],
                    required_imports=["express", "cors", "./src/config/db.js", "./src/routes/api.js"],
                    related_apis=all_api_paths[:20],
                ),
                PlannedFileSpec(
                    path="backend/tests/health.test.js",
                    layer="test",
                    purpose="Automated backend health, auth, RBAC, and CRUD verification script using Node test runner",
                    depends_on=["backend/server.js", "backend/src/routes/api.js"],
                    related_entities=entity_names,
                ),
            ])
        else:
            planned.extend([
                PlannedFileSpec(
                    path="backend/requirements.txt",
                    layer="backend",
                    purpose=f"FastAPI and {database_type} driver requirements",
                ),
                PlannedFileSpec(
                    path="backend/.env.example",
                    layer="backend",
                    purpose="Backend environment variables template",
                ),
                PlannedFileSpec(
                    path="backend/database.py",
                    layer="backend",
                    purpose=f"Database connection manager ({database_type}) with explicit DATABASE_URL health check and safe fallback store",
                    depends_on=["backend/requirements.txt"],
                    exports=["db_status", "get_collection"],
                    related_entities=entity_names,
                ),
                PlannedFileSpec(
                    path="backend/models.py",
                    layer="backend",
                    purpose="Pydantic validation models and relationships derived from entity schemas",
                    depends_on=["backend/requirements.txt"],
                    exports=["ENTITY_MODELS", "LoginRequest", "RegisterRequest"],
                    related_entities=entity_names,
                ),
            ])
            if auth_req.get("enabled", True):
                planned.append(
                    PlannedFileSpec(
                        path="backend/auth.py",
                        layer="backend",
                        purpose="Role-based access control, password hashing, and token verification helpers",
                        depends_on=["backend/database.py", "backend/models.py"],
                        exports=["require_roles", "require_permission", "auth_router", "ROLE_PERMISSIONS"],
                        related_apis=["POST /api/auth/login", "POST /api/auth/register", "GET /api/auth/me"],
                    )
                )
            route_deps = ["backend/models.py", "backend/database.py"]
            if auth_req.get("enabled", True):
                route_deps.append("backend/auth.py")
            planned.extend([
                PlannedFileSpec(
                    path="backend/routes.py",
                    layer="backend",
                    purpose="REST CRUD, search, filtering, pagination, and workflow routers for every domain entity",
                    depends_on=route_deps,
                    exports=["router"],
                    related_entities=entity_names,
                    related_apis=all_api_paths[:20],
                ),
                PlannedFileSpec(
                    path="backend/main.py",
                    layer="backend",
                    purpose="FastAPI entrypoint mounting domain routers, CORS, OpenAPI docs, and health diagnostics",
                    depends_on=["backend/routes.py", "backend/database.py"]
                    + (["backend/auth.py"] if auth_req.get("enabled", True) else []),
                    exports=["app"],
                    related_apis=all_api_paths[:20],
                ),
                PlannedFileSpec(
                    path="backend/tests/test_api.py",
                    layer="test",
                    purpose="FastAPI TestClient health, auth, RBAC, and CRUD endpoint verification tests",
                    depends_on=["backend/main.py", "backend/routes.py"],
                    related_entities=entity_names,
                ),
            ])
        planned.extend([
            PlannedFileSpec(path="start.sh", layer="startup", purpose="Unix startup script for frontend & backend"),
            PlannedFileSpec(path="start.bat", layer="startup", purpose="Windows startup script for frontend & backend"),
        ])

    planned.append(PlannedFileSpec(path="README.md", layer="docs", purpose="Setup, architecture overview, database configuration, and API endpoints"))

    ordered_dicts, dep_report = resolve_dependency_order([p.model_dump() for p in planned])
    ordered_specs = [PlannedFileSpec.model_validate(item) for item in ordered_dicts]

    dirs = sorted({"/".join(f.path.split("/")[:-1]) for f in ordered_specs if "/" in f.path})
    dep_map = {f.path: f.depends_on for f in ordered_specs if f.depends_on}
    db_schemas = [dict(c) if isinstance(c, dict) else c.model_dump() for c in (spec.get("database_requirements") or [])]

    return ArchitecturePlan(
        project_name=brand,
        slug=slug,
        layout_shell=layout_shell,
        frontend_stack=frontend_stack,
        backend_stack=backend_stack,
        database_type=database_type,
        include_backend=include_backend,
        directories=dirs,
        planned_files=ordered_specs,
        implementation_order=["config", "style", "data", "service", "hook", "component", "page", "entry", "backend", "test", "startup", "docs"],
        topological_order=dep_report["resolved_order"],
        dependencies=dep_map,
        dependency_health=dep_report,
        api_contracts=all_api_contracts,
        database_schemas=db_schemas,
        shared_state_design=f"Centralized store managing {len(entities)} entities, roles, and page navigation ({frontend_stack} + {backend_stack}/{database_type}).",
        api_integration_notes=(
            f"Set VITE_API_URL in .env to connect frontend apiClient to {backend_stack} ({database_type}); Vite proxies /api in local dev."
            if include_backend
            else "Standalone client-side web application; no external backend server required."
        ),
    ).model_dump()


async def plan_architecture_async(
    spec: Dict[str, Any],
    provider: Optional[BaseAIProvider] = None,
) -> Dict[str, Any]:
    """
    LLM-first Architecture Planner reading ProjectSpecification and producing a
    dependency-ordered ArchitecturePlan. Enriches and topologically sorts planned_files
    and falls back to the deterministic planner ONLY on provider error or unconfigured mode.
    """
    active_provider = provider or get_ai_provider()
    fallback_base = build_deterministic_architecture_plan(spec)

    if active_provider.is_llm:
        try:
            compact_spec = {
                "project_name": spec.get("project_name"),
                "brand_name": spec.get("brand_name"),
                "slug": spec.get("slug"),
                "frontend_stack": fallback_base["frontend_stack"],
                "backend_stack": fallback_base["backend_stack"],
                "database_type": fallback_base["database_type"],
                "include_backend": fallback_base["include_backend"],
                "roles": [r.get("name") for r in spec.get("roles", [])],
                "pages": [{"name": p.get("name"), "route": p.get("route"), "entities_used": p.get("entities_used", [])} for p in spec.get("pages", [])],
                "entities": [e.get("name") for e in spec.get("entities", [])],
            }
            prompt = (
                f"Compact ProjectSpecification:\n{json.dumps(compact_spec, indent=2)}\n\n"
                "Return the compact ArchitecturePlan JSON with dependency-ordered planned_files."
            )
            raw_plan = await active_provider.generate_json(
                prompt=prompt,
                system_prompt=ARCHITECTURE_PLANNER_SYSTEM_PROMPT,
                schema_model=None,
                temperature=0.2,
            )
            raw_plan["project_name"] = raw_plan.get("project_name") or fallback_base["project_name"]
            raw_plan["slug"] = raw_plan.get("slug") or fallback_base["slug"]
            raw_plan["frontend_stack"] = fallback_base["frontend_stack"]
            raw_plan["backend_stack"] = fallback_base["backend_stack"]
            raw_plan["database_type"] = fallback_base["database_type"]
            raw_plan["include_backend"] = fallback_base["include_backend"]
            raw_plan["layout_shell"] = normalize_layout_style(
                raw_plan.get("layout_shell"),
                application_category=spec.get("application_category", ""),
                default_layout=fallback_base["layout_shell"],
            )
            if raw_plan["layout_shell"] not in VALID_LAYOUT_STYLES:
                raw_plan["layout_shell"] = fallback_base["layout_shell"]

            llm_planned = list(raw_plan.get("planned_files") or [])
            if not raw_plan["include_backend"]:
                llm_planned = [f for f in llm_planned if isinstance(f, dict) and not str(f.get("path", "")).startswith("backend/")]

            # Preserve LLM's explicit dependency topology; only enrich from fallback_base where missing
            llm_planned_paths = {str(item.get("path", "")).strip() for item in llm_planned if isinstance(item, dict)}
            fallback_by_path = {f["path"]: f for f in fallback_base["planned_files"]}
            merged_planned: List[Dict[str, Any]] = []
            seen_llm_paths: Set[str] = set()
            fallback_injected_paths: Set[str] = set()
            for item in llm_planned:
                if not isinstance(item, dict) or not item.get("path"):
                    continue
                p = str(item["path"]).strip()
                seen_llm_paths.add(p)
                base_meta = fallback_by_path.get(p, {})
                explicit_deps = item.get("depends_on")
                if explicit_deps is not None:
                    deps_list = list(dict.fromkeys(explicit_deps))
                else:
                    # Only inherit fallback depends_on targets that exist within the LLM's chosen architecture
                    deps_list = [d for d in (base_meta.get("depends_on") or []) if d in llm_planned_paths]
                merged_planned.append({
                    **base_meta,
                    **item,
                    "layer": normalize_planned_file_layer(item.get("layer") or base_meta.get("layer"), p),
                    "depends_on": deps_list,
                    "exports": list(dict.fromkeys((item.get("exports") or []) or (base_meta.get("exports") or []))),
                    "required_imports": list(dict.fromkeys((item.get("required_imports") or []) or (base_meta.get("required_imports") or []))),
                    "related_entities": list(dict.fromkeys((item.get("related_entities") or []) or (base_meta.get("related_entities") or []))),
                    "related_apis": list(dict.fromkeys((item.get("related_apis") or []) or (base_meta.get("related_apis") or []))),
                })

            must_have_layers = {"config", "style", "data", "service", "hook", "entry", "page", "docs", "startup", "test"}
            for req in fallback_base["planned_files"]:
                p = req["path"]
                if p not in seen_llm_paths:
                    if req["layer"] in must_have_layers or (raw_plan["include_backend"] and req["layer"] == "backend"):
                        merged_planned.append(req)
                        seen_llm_paths.add(p)
                        fallback_injected_paths.add(p)

            # Pull in component dependencies only when needed by fallback-injected pages/entries
            referenced_deps = {
                dep
                for item in merged_planned
                if item.get("path") in fallback_injected_paths
                for dep in (item.get("depends_on") or [])
            }
            for req in fallback_base["planned_files"]:
                p = req["path"]
                if p not in seen_llm_paths and p in referenced_deps:
                    merged_planned.append(req)
                    seen_llm_paths.add(p)

            ordered_files, dep_report = resolve_dependency_order(merged_planned)
            raw_plan["planned_files"] = ordered_files
            raw_plan["topological_order"] = dep_report["resolved_order"]
            raw_plan["dependencies"] = {f["path"]: f["depends_on"] for f in ordered_files if f.get("depends_on")}
            raw_plan["dependency_health"] = dep_report
            raw_plan["directories"] = sorted({"/".join(f["path"].split("/")[:-1]) for f in ordered_files if "/" in f["path"]})
            raw_plan["api_contracts"] = fallback_base["api_contracts"]
            raw_plan["database_schemas"] = fallback_base["database_schemas"]

            plan = ArchitecturePlan.model_validate(raw_plan).model_dump()
            return plan
        except Exception as exc:
            logger.warning("LLM architecture planning failed; using dependency-ordered structural planner: %s", exc)

    return fallback_base
