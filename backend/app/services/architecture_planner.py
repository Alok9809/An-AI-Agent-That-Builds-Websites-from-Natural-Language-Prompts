import json
import logging
import re
from typing import Any, Dict, List, Optional

from app.schemas.generation import ArchitecturePlan, PlannedFileSpec
from app.services.ai_provider import BaseAIProvider, get_ai_provider

logger = logging.getLogger("forma.architecture_planner")

ARCHITECTURE_PLANNER_SYSTEM_PROMPT = """You are a Principal Full-Stack Software Architect.
Given a ProjectSpecification JSON, design a complete, modular, project-specific multi-file React + Vite + Tailwind CSS + FastAPI architecture.

Return a single JSON object matching the ArchitecturePlan schema:
{
  "project_name": "...",
  "slug": "...",
  "layout_shell": "sidebar_workspace" | "topbar_storefront" | "hybrid_portal" | "editorial_showcase",
  "include_backend": true | false,
  "directories": ["src/components", "src/pages", "src/services", "src/hooks", "src/data", "backend"],
  "planned_files": [
    {
      "path": "src/pages/StudentsPage.jsx",
      "layer": "page",
      "purpose": "Student enrollment, directory, search/filter, and profile drawer",
      "depends_on": ["src/data/seedData.js", "src/components/DataTable.jsx"],
      "exports": ["default StudentsPage"]
    }
  ],
  "shared_state_design": "...",
  "api_integration_notes": "..."
}

Important Rules:
1. Tailor planned_files specifically to THIS application's domain, workflows, roles, and pages (e.g., domain-specific reusable components, hooks, pages, and backend routers).
2. Always include these foundational/wiring files in planned_files:
   - package.json (layer="config")
   - vite.config.js (layer="config")
   - index.html (layer="entry")
   - src/index.css (layer="style")
   - src/main.jsx (layer="entry")
   - src/data/seedData.js (layer="data")
   - src/services/apiClient.js (layer="service")
   - src/hooks/useAppStore.js (layer="hook")
   - src/components/AppShell.jsx (layer="component")
   - Domain-specific reusable components (layer="component")
   - One src/pages/<PageName>Page.jsx per page in ProjectSpecification.pages (layer="page")
   - src/App.jsx (layer="entry")
   - Backend files when include_backend=true: backend/models.py, backend/database.py, backend/auth.py (if auth enabled), backend/routes.py, backend/main.py, backend/.env.example (layer="backend")
   - README.md (layer="docs")
3. Use ONLY npm dependencies: react, react-dom, lucide-react, clsx, tailwind-merge (plus relative imports).
4. Return ONLY raw JSON with no markdown fences."""


def _pascal_case(name: str) -> str:
    parts = re.split(r"[^a-zA-Z0-9]+", name or "Module")
    cleaned = "".join(p[:1].upper() + p[1:] for p in parts if p)
    return cleaned or "Module"


def build_deterministic_architecture_plan(spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Generic structural planner derived strictly from ProjectSpecification pages, entities,
    roles, auth_requirements, and api_requirements (zero category-based branches).
    Used when no external LLM is configured or LLM planning fails.
    """
    brand = spec.get("brand_name") or spec.get("project_name") or "FORMA App"
    slug = spec.get("slug") or "forma-app"
    ui_prefs = spec.get("ui_preferences") or {}
    layout_shell = ui_prefs.get("layout_style", "sidebar_workspace")
    pages = spec.get("pages") or []
    entities = spec.get("entities") or []
    auth_req = spec.get("auth_requirements") or {}
    include_backend = bool(
        spec.get("needs_backend_scaffolding", True)
        and (spec.get("api_requirements") or spec.get("database_requirements"))
    )

    planned: List[PlannedFileSpec] = [
        PlannedFileSpec(path="package.json", layer="config", purpose="NPM dependencies and Vite build scripts"),
        PlannedFileSpec(path="vite.config.js", layer="config", purpose="Vite React plugin configuration"),
        PlannedFileSpec(path="index.html", layer="entry", purpose=f"HTML entrypoint loading fonts and root mount for {brand}"),
        PlannedFileSpec(path="src/index.css", layer="style", purpose="Tailwind CSS setup and CSS custom design tokens"),
        PlannedFileSpec(path="src/main.jsx", layer="entry", purpose="React 19 root mount"),
        PlannedFileSpec(path="src/data/seedData.js", layer="data", purpose="Application spec, role definitions, entity schemas, and initial seed records", exports=["APP_SPEC", "ROLES", "ENTITY_SCHEMAS", "SEED_RECORDS"]),
        PlannedFileSpec(path="src/services/apiClient.js", layer="service", purpose="API client integrating with backend REST routes when VITE_API_URL is set, with honest localStorage fallback", exports=["apiClient", "BACKEND_CONFIG_STATUS"]),
        PlannedFileSpec(path="src/hooks/useAppStore.js", layer="hook", purpose="Central state store managing CRUD, workflows, role switching, auth session, and notifications", depends_on=["src/data/seedData.js", "src/services/apiClient.js"], exports=["useAppStore"]),
        PlannedFileSpec(path="src/components/AppShell.jsx", layer="component", purpose=f"Responsive {layout_shell} navigation shell, role switcher, and backend status banner", exports=["default AppShell"]),
        PlannedFileSpec(path="src/components/DataTable.jsx", layer="component", purpose="Searchable, filterable, sortable, paginated CRUD table with workflow status controls", exports=["default DataTable"]),
        PlannedFileSpec(path="src/components/EntityFormModal.jsx", layer="component", purpose="Schema-driven validated create/edit modal form", exports=["default EntityFormModal"]),
        PlannedFileSpec(path="src/components/AuthModal.jsx", layer="component", purpose="Authentication & role-switch modal", exports=["default AuthModal"]),
    ]

    page_paths: List[str] = []
    for pg in pages:
        comp_name = f"{_pascal_case(pg.get('name', 'Overview'))}Page"
        fpath = f"src/pages/{comp_name}.jsx"
        if fpath not in page_paths:
            page_paths.append(fpath)
            planned.append(
                PlannedFileSpec(
                    path=fpath,
                    layer="page",
                    purpose=pg.get("purpose") or f"Interactive workspace for {pg.get('name')}",
                    depends_on=["src/components/DataTable.jsx", "src/components/EntityFormModal.jsx", "src/data/seedData.js"],
                    exports=[f"default {comp_name}"],
                )
            )

    planned.append(
        PlannedFileSpec(
            path="src/App.jsx",
            layer="entry",
            purpose="Root router, store provider, and navigation across all planned pages",
            depends_on=["src/hooks/useAppStore.js", "src/components/AppShell.jsx", "src/components/AuthModal.jsx"] + page_paths,
            exports=["default App"],
        )
    )

    if include_backend:
        planned.extend([
            PlannedFileSpec(path="backend/database.py", layer="backend", purpose="Database connection manager with explicit DATABASE_URL check and honest in-memory fallback warning", exports=["db_status", "get_collection"]),
            PlannedFileSpec(path="backend/models.py", layer="backend", purpose="Pydantic validation models and relationships derived from entity schemas"),
            PlannedFileSpec(path="backend/routes.py", layer="backend", purpose="REST CRUD and workflow routers for every domain entity", depends_on=["backend/models.py", "backend/database.py"], exports=["router"]),
            PlannedFileSpec(path="backend/main.py", layer="backend", purpose="FastAPI entrypoint mounting domain routers, CORS, and health diagnostics", depends_on=["backend/routes.py", "backend/database.py"]),
            PlannedFileSpec(path="backend/.env.example", layer="backend", purpose="Backend environment variables template"),
        ])
        if auth_req.get("enabled", True):
            planned.insert(
                -2,
                PlannedFileSpec(path="backend/auth.py", layer="backend", purpose="Role-based access control and token verification helpers", exports=["require_roles", "auth_router"]),
            )

    planned.append(PlannedFileSpec(path="README.md", layer="docs", purpose="Setup, architecture overview, database configuration, and API endpoints"))

    dirs = sorted({"/".join(f.path.split("/")[:-1]) for f in planned if "/" in f.path})
    return ArchitecturePlan(
        project_name=brand,
        slug=slug,
        layout_shell=layout_shell,
        include_backend=include_backend,
        directories=dirs,
        planned_files=planned,
        shared_state_design=f"Centralized store managing {len(entities)} entities, roles, and page navigation.",
        api_integration_notes="Set VITE_API_URL in .env to connect frontend apiClient to backend/main.py; configure DATABASE_URL for persistent MongoDB/SQL storage.",
    ).model_dump()


async def plan_architecture_async(
    spec: Dict[str, Any],
    provider: Optional[BaseAIProvider] = None,
) -> Dict[str, Any]:
    """
    LLM-first Architecture Planner reading ProjectSpecification and producing a
    project-specific ArchitecturePlan. Falls back to generic structural planner
    only when no LLM is configured or LLM planning fails.
    """
    active_provider = provider or get_ai_provider()
    if active_provider.is_llm:
        try:
            prompt = (
                "ProjectSpecification JSON:\n"
                f"{json.dumps(spec, indent=2)}\n\n"
                "Design the complete ArchitecturePlan JSON tailored specifically to this application."
            )
            plan = await active_provider.generate_json(
                prompt=prompt,
                system_prompt=ARCHITECTURE_PLANNER_SYSTEM_PROMPT,
                schema_model=ArchitecturePlan,
                temperature=0.2,
            )
            # Guarantee core build/entry files exist in the plan
            existing_paths = {f["path"] for f in plan.get("planned_files", [])}
            fallback_base = build_deterministic_architecture_plan(spec)
            for req in fallback_base["planned_files"]:
                if req["path"] in {"package.json", "vite.config.js", "index.html", "src/index.css", "src/main.jsx", "src/App.jsx", "README.md"} and req["path"] not in existing_paths:
                    plan["planned_files"].append(req)
            return plan
        except Exception as exc:
            logger.warning("LLM architecture planning failed; using generic structural planner: %s", exc)

    return build_deterministic_architecture_plan(spec)
