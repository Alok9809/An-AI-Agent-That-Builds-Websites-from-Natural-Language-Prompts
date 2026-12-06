import asyncio
import json
import sys
from pathlib import Path
from typing import Dict, Optional

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.services.agent_orchestrator import AgentOrchestrator  # noqa: E402
from app.services.ai_provider import BaseAIProvider, LocalOllamaProvider, UnconfiguredAIProvider  # noqa: E402
from app.services.architecture_planner import (  # noqa: E402
    build_deterministic_architecture_plan,
    normalize_planned_file_layer,
    plan_architecture_async,
    resolve_dependency_order,
)
from app.services.code_generator import synthesize_project_from_spec  # noqa: E402
from app.services.code_validator import repair_project_files_async, validate_project_files  # noqa: E402
from app.services.debugging_loop import run_autonomous_debug_loop  # noqa: E402
from app.services.modification_engine import modify_project_files_async  # noqa: E402
from app.services.project_memory import load_project_context  # noqa: E402
from app.services.prompt_analyzer import analyze_prompt_requirements_async  # noqa: E402
from app.services.sandbox_runner import sandbox_runner  # noqa: E402
from app.services.workspace_manager import workspace_manager  # noqa: E402


class _MockOllamaOrchestratorProvider(LocalOllamaProvider):
    """Simulates local Ollama generation without hitting a live daemon."""

    def __init__(self, spec_payload: dict):
        super().__init__(model_name="qwen2.5-coder:7b", base_url="http://localhost:11434/v1", concurrency=2)
        self.spec_payload = spec_payload
        self.generated_paths = []

    async def generate(self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4, json_mode: bool = False) -> str:
        if json_mode and "ProjectSpecification" in (system_prompt or ""):
            return json.dumps(self.spec_payload)
        if json_mode and "ArchitecturePlan" in (system_prompt or ""):
            return json.dumps({"layout_shell": "sidebar_workspace", "planned_files": []})

        # Page generation prompt: Write src/pages/<Name>.jsx
        if "Write src/pages/" in prompt:
            fpath = prompt.split("Write ", 1)[1].split(" ", 1)[0].strip()
            self.generated_paths.append(fpath)
            comp = fpath.split("/")[-1].replace(".jsx", "")
            return (
                "import React, { useState } from 'react';\n"
                "import { Search, Plus } from 'lucide-react';\n"
                f"export default function {comp}({{ store }}) {{\n"
                "  const [q, setQ] = useState('');\n"
                f"  return <div className='p-6'><h1>{comp}</h1><input value={{q}} onChange={{e => setQ(e.target.value)}} /></div>;\n"
                "}\n"
            )

        # Backend generation prompt: Write complete production code for `backend/...`
        if "Write complete production code for `backend/" in prompt:
            bpath = prompt.split("Write complete production code for `", 1)[1].split("`", 1)[0].strip()
            self.generated_paths.append(bpath)
            if bpath == "backend/database.py":
                return (
                    "import sqlite3\n"
                    "def db_status():\n"
                    "    return {'type': 'sqlite', 'configured': True, 'mode': 'ai_sqlite'}\n"
                    "def get_collection(name):\n"
                    "    return []\n"
                )
            if bpath == "backend/models.py":
                return (
                    "from pydantic import BaseModel\n"
                    "ENTITY_MODELS = {'Student': {'fields': ['name', 'email']}}\n"
                    "class LoginRequest(BaseModel):\n    email: str\n    password: str\n"
                    "class RegisterRequest(BaseModel):\n    name: str\n    email: str\n    password: str\n"
                )
            if bpath == "backend/auth.py":
                return (
                    "from fastapi import APIRouter, HTTPException\n"
                    "ROLE_PERMISSIONS = {'Admin': ['create', 'read', 'update', 'delete']}\n"
                    "auth_router = APIRouter(prefix='/api/auth')\n"
                    "def require_roles(*roles):\n    return list(roles)\n"
                    "def require_permission(action):\n    return action\n"
                )
            if bpath == "backend/routes.py":
                return (
                    "from fastapi import APIRouter\n"
                    "router = APIRouter(prefix='/api')\n"
                    "@router.get('/students')\n"
                    "def list_students():\n    return {'items': [], 'total': 0}\n"
                )
            if bpath == "backend/main.py":
                return (
                    "from fastapi import FastAPI\n"
                    "from database import db_status\n"
                    "from routes import router\n"
                    "from auth import auth_router\n"
                    "app = FastAPI(title='AI Generated API')\n"
                    "@app.get('/health')\n"
                    "def health():\n    return {'status': 'ok', 'database': db_status()}\n"
                    "app.include_router(auth_router)\n"
                    "app.include_router(router)\n"
                )
        return "export default function Placeholder() { return null; }\n"


def test_dynamic_ollama_payload_preserves_modelfile_by_default(monkeypatch):
    monkeypatch.setattr(settings, "AI_NUM_CTX", None)
    monkeypatch.setattr(settings, "AI_MAX_OUTPUT_TOKENS", None)
    provider = LocalOllamaProvider(model_name="qwen2.5-coder:7b", base_url="http://localhost:11434/v1")
    payload = provider._build_payload("hello", "sys", temperature=None, json_mode=True, stream=True)
    # Modelfile settings preserved: no forced num_ctx=4096 or num_predict=2400
    assert "options" not in payload
    assert "max_tokens" not in payload

    custom = LocalOllamaProvider(
        model_name="qwen2.5-coder:7b",
        base_url="http://localhost:11434/v1",
        num_ctx=16384,
        max_output_tokens=6144,
    )
    custom_payload = custom._build_payload("hello", "sys", temperature=0.1, json_mode=False, stream=True)
    assert custom_payload["options"]["num_ctx"] == 16384
    assert custom_payload["options"]["num_predict"] == 6144
    assert custom_payload["max_tokens"] == 6144


def test_topological_dependency_sorting_and_cycle_detection():
    planned = [
        {"path": "src/App.jsx", "layer": "entry", "depends_on": ["src/pages/HomePage.jsx", "src/hooks/useAppStore.js"], "purpose": "root"},
        {"path": "src/pages/HomePage.jsx", "layer": "page", "depends_on": ["src/hooks/useAppStore.js"], "purpose": "home"},
        {"path": "src/hooks/useAppStore.js", "layer": "hook", "depends_on": ["src/data/seedData.js"], "purpose": "store"},
        {"path": "src/data/seedData.js", "layer": "data", "depends_on": [], "purpose": "seed"},
        {"path": "src/data/seedData.js", "layer": "data", "depends_on": [], "purpose": "dup"},
    ]
    ordered, report = resolve_dependency_order(planned)
    paths = [p["path"] for p in ordered]
    assert paths.index("src/data/seedData.js") < paths.index("src/hooks/useAppStore.js")
    assert paths.index("src/hooks/useAppStore.js") < paths.index("src/pages/HomePage.jsx")
    assert paths.index("src/pages/HomePage.jsx") < paths.index("src/App.jsx")
    assert report["duplicate_paths"] == ["src/data/seedData.js"]

    cyclic = [
        {"path": "src/a.js", "layer": "service", "depends_on": ["src/b.js"], "purpose": "a"},
        {"path": "src/b.js", "layer": "service", "depends_on": ["src/a.js"], "purpose": "b"},
    ]
    _, cyc_report = resolve_dependency_order(cyclic)
    assert cyc_report["valid"] is False
    assert set(cyc_report["circular_dependencies"]) == {"src/a.js", "src/b.js"}


def test_unrestricted_local_llm_generates_all_pages_and_ai_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "AI_ENABLE_BACKEND_LLM", True)
    monkeypatch.setattr(settings, "AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM", True)

    six_page_sms_spec = {
        "project_name": "EduCore",
        "brand_name": "EduCore",
        "application_category": "Student Management System",
        "frontend_stack": "react-vite",
        "backend_stack": "fastapi",
        "database_type": "sqlite",
        "ui_preferences": {"layout_style": "sidebar_workspace", "theme_mode": "dark"},
        "roles": ["Admin", "Faculty", "Student"],
        "pages": [
            {"name": "Overview", "route": "/overview"},
            {"name": "Students", "route": "/students"},
            {"name": "Courses", "route": "/courses"},
            {"name": "Attendance", "route": "/attendance"},
            {"name": "Examinations", "route": "/examinations"},
            {"name": "Fee Management", "route": "/fees"},
        ],
        "entities": [
            {"name": "Student", "fields": ["name", "email", "roll_no"]},
            {"name": "Course", "fields": ["title", "code", "credits"]},
        ],
    }
    provider = _MockOllamaOrchestratorProvider(six_page_sms_spec)

    async def _run():
        orch = AgentOrchestrator(provider=provider)
        events = []
        async for evt in orch.execute_pipeline(
            project_id="proj-educore-all",
            prompt="Build a complete Student Management System with Admin, Faculty and Student roles, attendance, courses, examinations, results, fee management, authentication and analytics using SQLite.",
            run_live_build=False,
        ):
            events.append(evt)
        return events

    events = asyncio.run(_run())
    result_evt = next(e for e in events if e.get("stage") == "_orchestrator_result")
    files = result_evt["files"]
    file_statuses = result_evt["file_statuses"]
    summary = result_evt["generation_summary"]

    # CRITICAL: All 6 planned pages must be AI_GENERATED (NO 3-page LocalOllama cap)
    page_files = [p for p in files if p.startswith("src/pages/")]
    assert len(page_files) == 6
    for pf in page_files:
        assert file_statuses[pf] == "AI_GENERATED", f"{pf} had status {file_statuses[pf]}"

    # Backend files were genuinely generated by BackendAgent via AI
    assert file_statuses["backend/main.py"] == "AI_GENERATED"
    assert file_statuses["backend/routes.py"] == "AI_GENERATED"
    assert "ai_sqlite" in files["backend/database.py"]
    assert summary["counts"]["AI_GENERATED"] >= 10

    # Structured ProjectMemory persisted to workspace
    mem = load_project_context(workspace_manager.get_project_root("proj-educore-all", create=False))
    assert mem is not None
    assert "EduCore" in json.dumps(mem["specification"])
    assert len(mem["module_exports"]) > 0

    # Level 4/5 Runtime Check on the AI-generated SQLite FastAPI backend
    runtime_res = asyncio.run(sandbox_runner.run_functional_runtime_checks("proj-educore-all"))
    assert runtime_res["ok"] is True, runtime_res
    assert runtime_res["checks"]["fastapi_runtime_health"] is True
    assert "docker" in runtime_res["isolation"]["notice"].lower() or "subprocess" in runtime_res["isolation"]["notice"].lower()


def test_sandbox_rejects_unallowlisted_command_and_path_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    root = workspace_manager.get_project_root("proj-sec", create=True)

    with pytest.raises(ValueError, match="allowlist"):
        sandbox_runner._validate_command_and_cwd(["rm", "-rf", "/"], root, root)

    with pytest.raises(ValueError, match="escapes sandbox"):
        sandbox_runner._validate_command_and_cwd(["python", "--version"], root, root.parent)


def test_level1_and_2_validator_enforces_architecture_contracts():
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Hospital Management System with Patients, Doctors, Appointments and Pharmacy.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)
    assert validate_project_files(files, plan=plan)["valid"] is True

    # Missing critical planned file triggers Level 1 error
    missing_files = dict(files)
    missing_files.pop("backend/main.py", None)
    res_missing = validate_project_files(missing_files, plan=plan)
    assert res_missing["valid"] is False
    assert any("backend/main.py" in e["file"] for e in res_missing["errors"])


def test_six_domain_scenarios_distinct_and_functional():
    offline = UnconfiguredAIProvider()
    scenarios = [
        ("portfolio", "Build a personal developer portfolio website with home, projects and contact form.", "editorial_showcase", "none"),
        ("sms", "Build a complete Student Management System with Admin, Faculty and Student roles, attendance, courses, examinations, results, and fees using SQLite.", "sidebar_workspace", "fastapi"),
        ("hms", "Build a Hospital Management System with Patient, Doctor and Admin roles, appointments, pharmacy, and billing.", "sidebar_workspace", "fastapi"),
        ("ecom", "Build an E-Commerce Storefront with products, cart, checkout, orders, inventory, and customers using Node.js Express.", "topbar_storefront", "node-express"),
        ("crm", "Build a CRM SaaS platform with Leads, Contacts, Deals, Tasks, Pipeline analytics and Team roles.", "sidebar_workspace", "fastapi"),
        ("saas", "Build a multi-role B2B Analytics SaaS workspace with workspaces, billing, audit logs and API keys.", "sidebar_workspace", "fastapi"),
    ]

    entity_sets = []
    for label, prompt, expected_layout, expected_backend in scenarios:
        spec = asyncio.run(analyze_prompt_requirements_async(prompt, provider=offline))
        assert spec["ui_preferences"]["layout_style"] == expected_layout, f"{label} layout mismatch"
        assert spec["backend_stack"] == expected_backend, f"{label} backend mismatch"
        plan = build_deterministic_architecture_plan(spec)
        files = synthesize_project_from_spec(spec, plan)
        val = validate_project_files(files, plan=plan)
        assert val["valid"] is True, f"{label} failed validation: {val['errors']}"
        entity_sets.append((label, {e["name"] for e in spec.get("entities", [])}))

    # Verify non-portfolio enterprise domains produce distinct entity graphs
    non_portfolio = entity_sets[1:]
    for i in range(len(non_portfolio)):
        for j in range(i + 1, len(non_portfolio)):
            assert non_portfolio[i][1] != non_portfolio[j][1], f"{non_portfolio[i][0]} collided with {non_portfolio[j][0]}"


def test_express_server_create_app_contract_repaired(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build an E-Commerce Storefront with Node.js Express and MongoDB.",
            provider=UnconfiguredAIProvider(),
        )
    )
    files = synthesize_project_from_spec(spec)
    # Simulate LLM-generated backend/server.js exporting `app` without `createApp`
    files["backend/server.js"] = (
        "import express from 'express';\n"
        "export const app = express();\n"
        "app.get('/health', (_req, res) => res.json({ status: 'ok' }));\n"
        "export default app;\n"
    )
    pre_check = validate_project_files(files)
    assert pre_check["valid"] is False
    assert any("createApp" in e["error"] for e in pre_check["errors"])

    dbg = asyncio.run(
        run_autonomous_debug_loop(
            project_id="proj-express-repair",
            files=files,
            provider=UnconfiguredAIProvider(),
        )
    )
    assert dbg["success"] is True, dbg["validation"]
    assert "createApp" in dbg["files"]["backend/server.js"]


def test_architecture_layer_normalization_and_missing_react_hooks_repaired():
    # 1. Layer normalization eliminates invalid LLM layers like 'frontend', 'database', 'server'
    assert normalize_planned_file_layer("frontend", "src/pages/StudentsPage.jsx") == "page"
    assert normalize_planned_file_layer("frontend", "src/components/Navbar.jsx") == "component"
    assert normalize_planned_file_layer("database", "backend/database.py") == "backend"
    assert normalize_planned_file_layer("server", "backend/server.js") == "backend"

    class _InvalidLayersMockProvider(LocalOllamaProvider):
        def __init__(self):
            super().__init__(model_name="qwen2.5-coder:7b", base_url="http://localhost:11434/v1")

        async def generate(self, prompt: str, system_prompt=None, temperature: float = 0.4, json_mode: bool = False) -> str:
            return json.dumps({
                "layout_shell": "sidebar_workspace",
                "planned_files": [
                    {"path": "src/pages/AdminDashboardPage.jsx", "layer": "frontend", "purpose": "Dashboard"},
                    {"path": "backend/database.py", "layer": "database", "purpose": "DB"},
                    {"path": "backend/server.js", "layer": "server", "purpose": "API"},
                ],
            })

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a University Management System with Express and PostgreSQL.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = asyncio.run(plan_architecture_async(spec, provider=_InvalidLayersMockProvider()))
    assert plan["dependency_health"]["valid"] is True
    by_path = {p["path"]: p for p in plan["planned_files"]}
    assert by_path["src/pages/AdminDashboardPage.jsx"]["layer"] == "page"
    assert by_path["backend/server.js"]["layer"] == "backend"

    # 2. Missing React hook imports (`useState is not defined`) caught by validator and repaired cleanly
    files = synthesize_project_from_spec(spec, plan)
    broken_page = (
        "import React from 'react';\n"
        "export default function AdminDashboardPage({ store }) {\n"
        "  const [tab, setTab] = useState('all');\n"
        "  useEffect(() => {}, []);\n"
        "  return <div onClick={() => setTab('x')}>{tab}</div>;\n"
        "}\n"
    )
    files["src/pages/AdminDashboardPage.jsx"] = broken_page
    pre = validate_project_files(files)
    assert pre["valid"] is False
    assert any("useState" in e["error"] for e in pre["errors"])
    assert any("useEffect" in e["error"] for e in pre["errors"])

    repaired, notes = asyncio.run(repair_project_files_async(files, pre, provider=UnconfiguredAIProvider()))
    post = validate_project_files(repaired)
    assert post["valid"] is True, post["errors"]
    assert "useState" in repaired["src/pages/AdminDashboardPage.jsx"].splitlines()[0]
    assert "useEffect" in repaired["src/pages/AdminDashboardPage.jsx"].splitlines()[0]
    assert any("React hook" in n for n in notes)


def test_ollama_bootstrap_palette_and_opaque_roles_normalized():
    bootstrap_unisys_spec = {
        "project_name": "UniSys",
        "brand_name": "UniSys",
        "application_category": "Education Management",
        "frontend_stack": "react-vite",
        "backend_stack": "node-express",
        "database_type": "postgresql",
        "ui_preferences": {"layout_style": "sidebar_workspace", "theme_mode": "dark"},
        "color_palette": {
            "primary": "#0056b3",
            "secondary": "#007bff",
            "accent": "#28a745",
            "background": "#343a40",
            "surface": "#495057",
            "card": "#555960",
            "text": "#f8f9fa",
            "border": "#6c757d",
        },
        "roles": [
            {"name": "Admin", "description": "Administrator", "permissions": ["full_access"], "default_route": "/admin"},
            {"name": "Faculty", "description": "Department staff", "permissions": ["course_management"], "default_route": "/faculty"},
            {"name": "Student", "description": "Learner", "permissions": ["profile_management"], "default_route": "/student"},
        ],
        "pages": [{"name": "Admin Dashboard", "route": "/admin"}],
        "entities": [{"name": "Student", "fields": ["name", "email", "rollNo"]}],
    }

    provider = _MockOllamaOrchestratorProvider(bootstrap_unisys_spec)
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a University Management System with Admin, Faculty, and Student portals.",
            provider=provider,
        )
    )

    # Dated Bootstrap hexes (#0056b3, #343a40) must NOT survive into generated palette
    pal = spec["color_palette"]
    assert pal["primary"].upper() not in {"#0056B3", "#007BFF", "#3867FF"}
    assert pal["background"].upper() not in {"#343A40", "#495057", "#555960"}

    # Opaque permission tokens must expand cleanly to canonical CRUD checks
    by_role = {r["name"]: set(r["permissions"]) for r in spec["roles"]}
    assert {"create", "read", "update", "delete"}.issubset(by_role["Admin"])
    assert "read" in by_role["Faculty"]
    assert "read" in by_role["Student"]


def test_heroicons_repaired_and_bootstrap_classes_sanitized():
    from app.services.agent_orchestrator import sanitize_llm_page_theme

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a University Management System with Admin and Fee Management.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)

    corrupted_page = (
        "import React, { useState } from 'react';\n"
        "import { HiOutlineUserGroup, HiOutlineBuildingOffice, HiOutlineChartBar, HiSearch, Users } from 'lucide-react';\n"
        "export default function OverviewPage({ store }) {\n"
        "  const [q, setQ] = useState('');\n"
        "  return (\n"
        "    <div className='bg-[#343a40] p-4'>\n"
        "      <div className='bg-[#555960] border border-[#6c757d]'>\n"
        "        <HiOutlineUserGroup className='w-5 h-5' />\n"
        "        <HiOutlineBuildingOffice className='w-5 h-5' />\n"
        "        <HiOutlineChartBar className='w-5 h-5' />\n"
        "        <HiSearch className='w-4 h-4' />\n"
        "        <Users className='w-4 h-4' />\n"
        "        <button className='bg-[#0056b3]'>Save</button>\n"
        "      </div>\n"
        "    </div>\n"
        "  );\n"
        "}\n"
    )
    sanitized = sanitize_llm_page_theme(corrupted_page, spec)
    assert "#343a40" not in sanitized.lower()
    assert "#555960" not in sanitized.lower()
    assert "#0056b3" not in sanitized.lower()
    assert "#6c757d" not in sanitized.lower()

    files["src/pages/OverviewPage.jsx"] = sanitized
    val = validate_project_files(files, plan=plan)
    assert val["valid"] is True, val["errors"]
    cleaned_page = val["files"]["src/pages/OverviewPage.jsx"]
    assert "HiOutlineUserGroup" not in cleaned_page
    assert "HiOutlineBuildingOffice" not in cleaned_page
    assert "HiOutlineChartBar" not in cleaned_page
    assert "HiSearch" not in cleaned_page
    assert "<Users " in cleaned_page
    assert "<Building2 " in cleaned_page
    assert "<BarChart3 " in cleaned_page
    assert "<Search " in cleaned_page
    # Deduplicated import (`Users` appears only once inside import { ... } from 'lucide-react')
    import_line = next(ln for ln in cleaned_page.splitlines() if "from 'lucide-react'" in ln)
    assert import_line.count("Users") == 1


def test_generated_shared_primitives_support_flexible_props_and_store_signatures():
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Logistics Fleet Portal with Drivers, Vehicles and Dispatch.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)

    store_js = files["src/hooks/useAppStore.js"]
    assert "full_access" in store_js
    assert "isRecordObj" in store_js  # 2-arg & 3-arg updateRecord/deleteRecord support

    modal_jsx = files["src/components/EntityFormModal.jsx"]
    assert "_resolveEntityModalProps" in modal_jsx
    assert "onCreate" in modal_jsx and "onUpdate" in modal_jsx

    table_jsx = files["src/components/DataTable.jsx"]
    assert "_normalizeDataTableSchema" in table_jsx
    assert "columns" in table_jsx


def test_local_llm_streams_live_per_page_events_and_consolidates_bloated_specs(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "AI_ENABLE_BACKEND_LLM", False)
    monkeypatch.setattr(settings, "AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM", False)

    # 1. Bloated 14-page LLM spec consolidates cleanly to <=8 cohesive multi-entity workspace pages
    bloated_14_page_spec = {
        "project_name": "CampusOS",
        "brand_name": "CampusOS",
        "application_category": "Education Management",
        "frontend_stack": "react-vite",
        "backend_stack": "fastapi",
        "database_type": "sqlite",
        "ui_preferences": {"layout_style": "sidebar_workspace", "theme_mode": "dark"},
        "roles": ["Admin", "Faculty", "Student"],
        "pages": [
            {"name": f"Module {i}", "route": f"/module-{i}", "entities_used": ["Student"], "interactive_actions": [f"Action {i}"]}
            for i in range(1, 15)
        ],
        "entities": [{"name": "Student", "fields": ["name", "email", "rollNo"]}],
    }
    provider = _MockOllamaOrchestratorProvider(bloated_14_page_spec)

    async def _run():
        orch = AgentOrchestrator(provider=provider)
        events = []
        async for evt in orch.execute_pipeline(
            project_id="proj-campus-stream",
            prompt="Build a Student Management System with courses, exams and fees.",
            run_live_build=False,
        ):
            events.append(evt)
        return events

    events = asyncio.run(_run())
    result_evt = next(e for e in events if e.get("stage") == "_orchestrator_result")
    page_files = [p for p in result_evt["files"] if p.startswith("src/pages/")]
    assert len(page_files) == 8

    # All 14 interactive actions preserved across the consolidated spec
    all_actions = {a for pg in result_evt["specification"]["pages"] for a in pg.get("interactive_actions", [])}
    assert "Action 14" in all_actions

    # Stage 5 emits incremental per-page `Generating` & `AI_GENERATED` events live cleanly
    fe_msgs = [e.get("message", "") for e in events if e.get("stage") == "frontend_generation"]
    assert any("(1/8) Generating src/pages/" in m for m in fe_msgs)
    assert any("(1/8) AI_GENERATED: src/pages/" in m for m in fe_msgs)
    assert any("(8/8) AI_GENERATED: src/pages/" in m for m in fe_msgs)


def test_store_schemas_find_contract_repaired_and_runtime_verified(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build AcademiaPro Student Management System with Courses and Attendance.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)

    assert "getSchema" in files["src/hooks/useAppStore.js"]

    # Inject the exact buggy pattern observed in AcademiaPro UI screenshot
    files["src/pages/OverviewPage.jsx"] = (
        "import React, { useState } from 'react';\n"
        "import DataTable from '../components/DataTable';\n"
        "export default function OverviewPage({ store }) {\n"
        "  const [q, setQ] = useState('');\n"
        "  const schema = (store.schemas || []).find((s) => s.key === 'students') || store.schemas?.[0];\n"
        "  const rows = Array.isArray(store.records?.students) ? store.records.students : [];\n"
        "  return <div className='p-4'><h1>Overview</h1><DataTable schema={schema} records={rows} /></div>;\n"
        "}\n"
    )
    val = validate_project_files(files, plan=plan)
    assert val["valid"] is True, val["errors"]
    cleaned_files = val["files"]
    assert "(store.schemas || []).find" not in cleaned_files["src/pages/OverviewPage.jsx"]

    workspace_manager.sync_files("proj-schema-repair", cleaned_files)
    runtime_smoke = asyncio.run(sandbox_runner.run_frontend_syntax_and_runtime_check("proj-schema-repair"))
    assert runtime_smoke["ok"] is True, runtime_smoke


def test_build_and_repair_catches_jsx_syntax_error_and_repairs_before_showing_user(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "AI_ENABLE_BACKEND_LLM", False)
    monkeypatch.setattr(settings, "AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM", False)

    class _SyntaxBrokenThenRepairedProvider(BaseAIProvider):
        provider_name = "mock_repair_builder"
        model_name = "mock-builder"
        is_llm = True

        async def generate(self, prompt: str, system_prompt=None, temperature: float = 0.2, json_mode: bool = False) -> str:
            if json_mode and "ProjectSpecification" in (system_prompt or ""):
                return json.dumps({
                    "project_name": "RepairTestHub",
                    "brand_name": "RepairTestHub",
                    "application_category": "Task Tracker",
                    "frontend_stack": "react-vite",
                    "backend_stack": "none",
                    "database_type": "none",
                    "ui_preferences": {"layout_style": "sidebar_workspace", "theme_mode": "dark"},
                    "roles": ["Admin"],
                    "pages": [{"name": "Overview", "route": "/overview"}],
                    "entities": [{"name": "Task", "fields": ["title", "status"]}],
                })
            # DebuggingAgent repair call
            if "Build/Syntax/Runtime verification failed for `src/pages/OverviewPage.jsx`" in prompt:
                return (
                    "import React, { useState } from 'react';\n"
                    "export default function OverviewPage({ store }) {\n"
                    "  const [count] = useState(0);\n"
                    "  const schema = store.getSchema?.('tasks') || Object.values(store.schemas || {})[0];\n"
                    "  return <div className='p-6'><h1>{schema?.name || 'Tasks'}</h1><span>{count}</span></div>;\n"
                    "}\n"
                )
            # Initial FrontendAgent generation returns valid delimiter balance but malformed JSX runtime/tag mismatch
            if "Write src/pages/OverviewPage.jsx" in prompt:
                return (
                    "import React from 'react';\n"
                    "export default function OverviewPage({ store }) {\n"
                    "  return <div className='p-6'><span>Broken Tag</div>;\n"
                    "}\n"
                )
            return "export default function Stub() { return null; }\n"

        async def stream_generate(self, prompt: str, system_prompt=None, temperature: float = 0.2):
            yield "ok"

    async def _run():
        orch = AgentOrchestrator(provider=_SyntaxBrokenThenRepairedProvider())
        events = []
        async for evt in orch.execute_pipeline(
            project_id="proj-live-repair",
            prompt="Build a Task Tracker workspace",
            run_live_build=True,
            install_deps=False,
        ):
            events.append(evt)
        return events

    events = asyncio.run(_run())
    result_evt = next(e for e in events if e.get("stage") == "_orchestrator_result")
    assert result_evt["validation"]["valid"] is True
    assert result_evt["build"]["ok"] is True
    assert "Broken Tag" not in result_evt["files"]["src/pages/OverviewPage.jsx"]
    assert any(e.get("stage") == "debugging" for e in events)
    assert events[-2]["stage"] == "preview_starting"


def test_esm_commonjs_and_undeclared_backend_dep_caught_by_validator():
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build an Inventory App with Node.js Express and MongoDB.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)
    files["backend/server.js"] = (
        "const express = require('express');\n"
        "const helmet = require('helmet');\n"
        "const app = express();\n"
        "app.use(helmet());\n"
        "module.exports = { app };\n"
    )
    val = validate_project_files(files, plan=plan)
    assert val["valid"] is False
    errs = " | ".join(e["error"] for e in val["errors"])
    assert '"type": "module"' in errs or "CommonJS" in errs
    assert "helmet" in errs


def test_modification_coerces_array_and_placeholder_llm_output_and_verifies_runtime():
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Student Management System with React, Node.js and MongoDB.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)

    class _QuirkyModLLM(BaseAIProvider):
        provider_name = "mock_mod"
        model_name = "mock-qwen2.5-coder:7b"
        is_llm = True

        def __init__(self):
            self.calls = 0

        async def generate(self, prompt: str, system_prompt=None, temperature: float = 0.2, json_mode: bool = False) -> str:
            self.calls += 1
            if self.calls == 1:
                # Attempt 1 mimics qwen2.5-coder:7b returning an array instead of object (used to raise ValueError 500!)
                return json.dumps({
                    "summary": "Planned files to modify",
                    "modified_files": ["src/App.jsx", "src/index.css"],
                    "deleted_files": [],
                })
            # Attempt 2 includes both placeholder noise + prose AND one valid new page
            return json.dumps({
                "summary": "Added pricing page",
                "modified_files": {
                    "file_path": "The provided code snippet appears to be a React component.",
                    "src/pages/PricingPage.jsx": (
                        "import React from 'react';\n"
                        "export default function PricingPage({ store }) {\n"
                        "  return <div className='p-6 text-white'><h1>Tuition & Plans</h1></div>;\n"
                        "}\n"
                    ),
                },
                "deleted_files": [],
            })

        async def stream_generate(self, prompt: str, system_prompt=None, temperature: float = 0.2):
            yield "ok"

    updated, mod_paths, summary = asyncio.run(
        modify_project_files_async(
            files=files,
            instruction="Add a pricing section",
            spec=spec,
            provider=_QuirkyModLLM(),
            project_id=None,
        )
    )
    assert "file_path" not in updated
    assert "file_path" not in mod_paths
    assert "src/pages/PricingPage.jsx" in updated
    assert "Tuition & Plans" in updated["src/pages/PricingPage.jsx"]
    assert "Added pricing" in summary
    assert validate_project_files(updated)["valid"] is True


def test_modification_catches_runtime_error_and_repairs_before_returning(tmp_path, monkeypatch):
    from app.services import debugging_loop, modification_engine, sandbox_runner as sr_mod, workspace_manager as wm_mod

    local_wm = wm_mod.WorkspaceManager(base_dir=str(tmp_path))
    monkeypatch.setattr(modification_engine, "workspace_manager", local_wm)
    monkeypatch.setattr(debugging_loop, "workspace_manager", local_wm)
    monkeypatch.setattr(sr_mod, "workspace_manager", local_wm)
    monkeypatch.setattr(wm_mod, "workspace_manager", local_wm)

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a CRM Dashboard with React and Node.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)
    first_page = next(k for k in sorted(files) if k.startswith("src/pages/"))

    class _RuntimeBrokenModLLM(BaseAIProvider):
        provider_name = "mock_repair_mod"
        model_name = "mock-qwen3:8b"
        is_llm = True

        async def generate(self, prompt: str, system_prompt=None, temperature: float = 0.2, json_mode: bool = False) -> str:
            if system_prompt and "modifying an existing" in system_prompt:
                return json.dumps({
                    "summary": "Updated dashboard query",
                    "modified_files": {
                        first_page: (
                            "import React from 'react';\n"
                            "export default function UpdatedPage({ store }) {\n"
                            "  const schema = (store.schemas || []).find((s) => s.key === 'leads');\n"
                            "  return <div className='p-6'><span>Broken Tag</div>;\n"
                            "}\n"
                        )
                    },
                })
            return (
                "import React from 'react';\n"
                "export default function UpdatedPage({ store }) {\n"
                "  const schema = store.getSchema?.('leads') || Object.values(store.schemas || {})[0];\n"
                "  return <div className='p-6'><span>{schema?.name || 'Leads'}</span></div>;\n"
                "}\n"
            )

        async def stream_generate(self, prompt: str, system_prompt=None, temperature: float = 0.2):
            yield "ok"

    updated, mod_paths, _ = asyncio.run(
        modify_project_files_async(
            files=files,
            instruction="Update dashboard metrics layout",
            spec=spec,
            provider=_RuntimeBrokenModLLM(),
            project_id="proj-mod-repair",
        )
    )
    assert first_page in mod_paths
    assert "(store.schemas || []).find" not in updated[first_page]
    assert "Broken Tag" not in updated[first_page]


def test_edit_endpoints_never_leak_500_plaintext_on_unexpected_exception(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import ai_builder_service as aibs_mod

    async def _boom(*args, **kwargs):
        raise ValueError("unexpected LLM JSON shape: list instead of dict")

    monkeypatch.setattr(aibs_mod, "modify_project_files_async", _boom)
    client = TestClient(app)
    res = client.post(
        "/api/builder/edit",
        json={
            "prompt": "Add pricing section",
            "files": {"package.json": '{"name":"x"}', "src/App.jsx": "export default function App(){return null}"},
        },
    )
    assert res.status_code == 422
    assert "unexpected LLM JSON shape" in res.json()["detail"]


def test_modification_auto_completes_newly_imported_missing_page():
    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a College Management System with React and Node.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)

    class _PartialWiringLLM(BaseAIProvider):
        provider_name = "mock_partial_wiring"
        model_name = "mock-qwen2.5-coder:7b"
        is_llm = True

        async def generate(self, prompt: str, system_prompt=None, temperature: float = 0.2, json_mode: bool = False) -> str:
            if system_prompt and "modifying an existing" in system_prompt:
                app_code = files["src/App.jsx"]
                patched_app = "import PricingPage from './pages/PricingPage.jsx';\n" + app_code.replace(
                    "const { activeRoute } = store;",
                    "const { activeRoute } = store;\n    if (activeRoute === '/pricing') return <PricingPage store={store} />;",
                    1,
                )
                return json.dumps({
                    "summary": "Wired /pricing route into App.jsx",
                    "modified_files": {"src/App.jsx": patched_app},
                    "deleted_files": [],
                })
            # Synthesizer call for missing `src/pages/PricingPage.jsx`
            return (
                "import React from 'react';\n"
                "export default function PricingPage({ store }) {\n"
                "  return <section className='p-6'><h1>Plans & Pricing</h1></section>;\n"
                "}\n"
            )

        async def stream_generate(self, prompt: str, system_prompt=None, temperature: float = 0.2):
            yield "ok"

    updated, mod_paths, _ = asyncio.run(
        modify_project_files_async(
            files=files,
            instruction="Add a pricing page",
            spec=spec,
            provider=_PartialWiringLLM(),
            project_id=None,
        )
    )
    assert "src/App.jsx" in mod_paths
    assert "src/pages/PricingPage.jsx" in updated
    assert "src/pages/PricingPage.jsx" in mod_paths
    assert "Plans & Pricing" in updated["src/pages/PricingPage.jsx"]
    assert validate_project_files(updated)["valid"] is True


def test_validator_rejects_node_test_t_request_and_sanitize_guards_store_getschema():
    from app.services.code_validator import sanitize_runtime_contracts

    guarded, _ = sanitize_runtime_contracts(
        "const s = (store.schemas || []).find((x) => x.key === 'fees');\n"
        "const s2 = store.getSchema?.('fees');\n"
    )
    assert "store?.getSchema?.(" in guarded
    assert "Object.values(store?.schemas || {})" in guarded

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Student Management System with React, Node.js, Express and MongoDB.",
            provider=UnconfiguredAIProvider(),
        )
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)
    files["backend/tests/health.test.js"] = (
        "import test from 'node:test';\n"
        "import assert from 'node:assert/strict';\n"
        "import { createApp } from '../server.js';\n"
        "test('health', async (t) => { const r = await t.request(createApp()).get('/health'); assert.equal(r.status, 200); });\n"
    )
    val = validate_project_files(files, plan=plan)
    assert val["valid"] is False
    assert any("t.request" in e["error"] for e in val["errors"])


def test_local_ollama_express_keeps_test_harness_deterministic_for_speed(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_manager, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "AI_ENABLE_BACKEND_LLM", True)
    monkeypatch.setattr(settings, "AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM", False)

    calls = {"backend_paths": []}

    class _ExpressMockLocal(LocalOllamaProvider):
        provider_name = "local_llm"
        model_name = "qwen2.5-coder:7b"
        is_llm = True

        def __init__(self):
            super().__init__(model_name="qwen2.5-coder:7b", base_url="http://localhost:11434/v1")

        async def generate(self, prompt: str, system_prompt=None, temperature: float = 0.2, json_mode: bool = False) -> str:
            if system_prompt and "ProjectSpecification" in system_prompt:
                return json.dumps({
                    "project_name": "CampusFast",
                    "brand_name": "CampusFast",
                    "application_category": "Education",
                    "frontend_stack": "react-vite",
                    "backend_stack": "node-express",
                    "database_type": "mongodb",
                    "ui_preferences": {"layout_style": "sidebar_workspace", "theme_mode": "dark"},
                    "roles": ["Admin", "Teacher"],
                    "pages": [
                        {"name": "Dashboard", "route": "/dashboard", "entities_used": ["Student"]},
                        {"name": "Students", "route": "/students", "entities_used": ["Student"]},
                    ],
                    "entities": [{"name": "Student", "fields": ["name", "email"]}],
                })
            if "Write src/pages/" in prompt:
                return (
                    "import React from 'react';\n"
                    "export default function Page({ store = {} }) {\n"
                    "  const schema = store?.getSchema?.('students') || Object.values(store?.schemas || {})[0];\n"
                    "  return <div className='p-6 text-white'><h1>{schema?.name || 'Students'}</h1></div>;\n"
                    "}\n"
                )
            import re as _re
            b_match = _re.search(r"for `(backend/[^`]+)`", prompt)
            if b_match:
                calls["backend_paths"].append(b_match.group(1))
            if "Write complete production code for `backend/server.js`" in prompt:
                return (
                    "import express from 'express';\n"
                    "import { createApiRouter } from './src/routes/api.js';\n"
                    "export function createApp() {\n"
                    "  const app = express();\n"
                    "  app.get('/health', (_req, res) => res.json({ status: 'ok' }));\n"
                    "  app.use('/api', createApiRouter());\n"
                    "  return app;\n"
                    "}\n"
                    "export default createApp();\n"
                )
            if "Write complete production code for `backend/src/routes/api.js`" in prompt:
                return (
                    "import express from 'express';\n"
                    "import { getStore } from '../config/db.js';\n"
                    "import { ENTITY_SCHEMAS, SEED_DATA } from '../models/schemas.js';\n"
                    "export function createApiRouter() {\n"
                    "  const r = express.Router();\n"
                    "  r.get('/analytics', (_req, res) => res.json({ entities: Object.keys(ENTITY_SCHEMAS) }));\n"
                    "  r.get('/students', (_req, res) => res.json({ items: getStore('students', SEED_DATA.students || []) }));\n"
                    "  return r;\n"
                    "}\n"
                )
            return "export default {};\n"

        async def stream_generate(self, prompt: str, system_prompt=None, temperature: float = 0.2):
            yield "ok"

    async def _run():
        orch = AgentOrchestrator(provider=_ExpressMockLocal())
        events = []
        async for evt in orch.execute_pipeline(
            project_id="proj-fast-express",
            prompt="Build a Student Management System with React, Node.js, Express and MongoDB.",
            run_live_build=True,
            install_deps=False,
        ):
            events.append(evt)
        return events

    events = asyncio.run(_run())
    result_evt = next(e for e in events if e.get("stage") == "_orchestrator_result")
    assert result_evt["validation"]["valid"] is True
    assert result_evt["build"]["ok"] is True
    # Local Ollama Express generation must keep test harness deterministic (never wastes LLM calls on health.test.js)
    assert "backend/tests/health.test.js" not in calls["backend_paths"]
    assert "backend/src/middleware/auth.js" not in calls["backend_paths"]
    assert set(calls["backend_paths"]) == {"backend/src/routes/api.js"}


def test_fallback_page_escapes_braces_and_minified_spec_preserves_backend_scaffolding():
    """
    Baseline pages must stay syntactically balanced even when LLM-derived titles/purposes
    contain curly braces, quotes, or apostrophes, and minified backend specs must preserve
    backend scaffolding in ArchitecturePlan.
    """
    from app.schemas.generation import ProjectSpecification
    from app.services.architecture_planner import build_deterministic_architecture_plan
    from app.services.code_generator import _build_purpose_driven_fallback_page
    from app.services.code_validator import _check_balanced_delimiters, sanitize_runtime_contracts
    from app.services.prompt_analyzer import _normalize_llm_spec_payload, _reconcile_requested_stack

    jsx = _build_purpose_driven_fallback_page(
        {
            "name": "Entities",
            "route": "/entities",
            "purpose": "Manage {Student}'s \"Fees\" & 'Attendance records",
            "entities_used": ["Student"],
            "interactive_actions": [{"label": "Add Record"}, "Export CSV"],
        },
        {"entities": [{"name": "Student", "plural_name": "Students", "fields": []}]},
    )
    assert _check_balanced_delimiters(jsx) is None
    sanitized, _notes = sanitize_runtime_contracts(jsx)
    assert _check_balanced_delimiters(sanitized) is None
    assert '{"Entities"}' in jsx

    normalized = _normalize_llm_spec_payload(
        {
            "project_name": "CollegePortal",
            "brand_name": "CollegePortal",
            "backend_stack": "node-express",
            "database_type": "mongodb",
            "needs_backend_scaffolding": False,
            "roles": ["Admin"],
            "pages": [{"name": "Dashboard", "route": "/dashboard", "entities_used": ["Student"]}],
            "entities": [{"name": "Student", "fields": ["name", "email", "status"]}],
        },
        "Build a complete college student management system website",
        strict_layout=True,
    )
    spec = ProjectSpecification.model_validate(normalized).model_dump()
    spec = _reconcile_requested_stack(spec, "Build a complete college student management system website")
    assert spec["backend_stack"] == "node-express"
    assert spec["needs_backend_scaffolding"] is True
    plan = build_deterministic_architecture_plan(spec)
    assert plan["include_backend"] is True
    assert "backend/src/routes/api.js" in {f["path"] for f in plan["planned_files"]}


def test_modification_handles_modal_field_addition_with_schema_sync_and_patched_files():
    """
    Reproduces `"add the feild of address in the add student modal"` on full-stack Student
    Management workspaces:
    1. Impact analysis & token-budget selector must include `src/data/seedData.js` and
       `src/components/EntityFormModal.jsx` (without AuthModal hijacking the budget).
    2. `_coerce_modification_payload` must cleanly apply `patched_files` search/replace edits.
    3. When LLM fails to return valid file updates, `_apply_structural_modification` adds the
       `address` field to `ENTITY_SCHEMAS` + `backend/src/models/schemas.js` cleanly.
    """
    from app.services.ai_provider import UnconfiguredAIProvider
    from app.services.modification_engine import _coerce_modification_payload, modify_project_files_async
    from app.services.project_memory import analyze_change_impact, select_token_budget_context
    from app.services.prompt_analyzer import analyze_prompt_requirements_async

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a complete Student Management System using React, Tailwind CSS, Node.js, Express and MongoDB.",
            provider=UnconfiguredAIProvider(),
        )
    )
    files = synthesize_project_from_spec(spec)
    ins = "add the feild of address in the add student modal"

    imp = analyze_change_impact(files, ins, spec=spec)
    assert imp["needs_form_or_schema"] is True
    assert "src/data/seedData.js" in imp["candidate_files"]
    assert "src/components/EntityFormModal.jsx" in imp["candidate_files"]
    assert "src/components/AuthModal.jsx" not in imp["candidate_files"]

    selected, summary = select_token_budget_context(files, ins, impacted_paths=imp["candidate_files"], max_chars=18000)
    assert "src/data/seedData.js" in selected or "src/components/EntityFormModal.jsx" in selected
    assert summary["used_chars"] <= 18000

    # Test 1: Search/replace patch payload works cleanly via `_coerce_modification_payload`
    mod_map, deleted, _ = _coerce_modification_payload(
        {
            "summary": "Added address field via patch",
            "patched_files": {
                "src/components/EntityFormModal.jsx": [
                    {
                        "search": "Cancel\n            </button>",
                        "replace": "Discard\n            </button>",
                    }
                ]
            },
        },
        files,
    )
    assert "src/components/EntityFormModal.jsx" in mod_map
    assert "Discard" in mod_map["src/components/EntityFormModal.jsx"]
    assert deleted == []

    # Test 2: If a local LLM returns empty/non-dict JSON on the typoed modal field request,
    # structural fallback adds `address` cleanly across frontend + backend schemas & passes validation
    class _EmptyModLLM(BaseAIProvider):
        provider_name = "local_llm"
        model_name = "mock-empty-local"
        is_llm = True

        async def generate(self, prompt: str, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            return "Sure! Add an address field to the student modal."

        async def generate_json(self, prompt: str, system_prompt: str | None = None, schema_model=None, temperature: float = 0.2, max_retries: int | None = None):
            return {"summary": "Will update student modal"}

        async def stream_generate(self, prompt: str, system_prompt: str | None = None, temperature: float = 0.2):
            yield "ok"

    updated, modified_paths, mod_summary = asyncio.run(
        modify_project_files_async(files, ins, spec=spec, provider=_EmptyModLLM())
    )
    assert "src/data/seedData.js" in modified_paths
    assert '"name": "address"' in updated["src/data/seedData.js"]
    assert '"label": "Address"' in updated["src/data/seedData.js"]
    if "backend/src/models/schemas.js" in updated:
        assert "backend/src/models/schemas.js" in modified_paths
        assert '"name": "address"' in updated["backend/src/models/schemas.js"]
    assert "address" in mod_summary.lower()
    assert validate_project_files(updated)["valid"] is True


def test_mongodb_atlas_uses_sufficient_selection_timeout_and_retries(monkeypatch):
    """
    Atlas `mongodb+srv://` clusters must not fail prematurely with `serverSelectionTimeoutMS=3000`:
    1. `MongoDBManager.connect()` uses `serverSelectionTimeoutMS >= 15000` & `tlsCAFile` for Atlas URIs.
    2. Transient initial `ServerSelectionTimeoutError` triggers a clean retry and connects without
       falling back to in-memory storage.
    3. Placeholder URIs fail fast into resilient in-memory mode.
    """
    from pymongo.errors import ServerSelectionTimeoutError
    from app.core.config import settings
    from app.db import mongodb as mongo_mod

    captured_calls = []
    ping_attempts = {"n": 0}

    class _FakeAdmin:
        async def command(self, name):
            assert name == "ping"
            ping_attempts["n"] += 1
            if ping_attempts["n"] == 1:
                raise ServerSelectionTimeoutError("No replica set members found yet, Timeout: 3.0s")
            return {"ok": 1}

    class _FakeColl:
        async def create_index(self, *args, **kwargs):
            return "idx"

        async def find_one(self, *args, **kwargs):
            return {"email": "alex@forma.dev"}

        async def insert_one(self, *args, **kwargs):
            return None

    class _FakeDB:
        def __getitem__(self, name):
            return _FakeColl()

    class _FakeMotorClient:
        def __init__(self, uri, **kwargs):
            captured_calls.append((uri, kwargs))
            self.admin = _FakeAdmin()

        def __getitem__(self, db_name):
            return _FakeDB()

        def close(self):
            pass

    monkeypatch.setattr(mongo_mod.motor.motor_asyncio, "AsyncIOMotorClient", _FakeMotorClient)
    monkeypatch.setattr(settings, "MONGODB_URI", "mongodb+srv://user:pass@cluster0.example.mongodb.net/?retryWrites=true&w=majority")
    monkeypatch.setattr(settings, "MONGODB_DATABASE", "forma")

    async def _run():
        mgr = mongo_mod.MongoDBManager()
        await mgr.connect()
        assert mgr.is_connected is True
        assert mgr._use_fallback is False
        assert ping_attempts["n"] == 2
        assert len(captured_calls) == 2
        _, kw = captured_calls[0]
        assert kw["serverSelectionTimeoutMS"] >= 15000
        assert kw["connectTimeoutMS"] >= 10000
        assert kw["tls"] is True
        assert "tlsCAFile" in kw

        # Placeholder URI skips remote handshake cleanly into resilient fallback
        monkeypatch.setattr(settings, "MONGODB_URI", "mongodb+srv://<username>:<password>@<cluster>.mongodb.net/")
        mgr2 = mongo_mod.MongoDBManager()
        await mgr2.connect()
        assert mgr2.is_connected is False
        assert mgr2._use_fallback is True
        assert len(captured_calls) == 2

    asyncio.run(_run())


def test_dashboard_stats_showing_zero_and_seed_exports_preserved_on_modification():
    """
    Reproduces `"bro in the dashboard the the count of students and courses and attendence are showing always 0"`
    and the `useAppStore.js` import failure when an LLM drops `APP_SPEC`/`ROLES`/`SEED_RECORDS` from `seedData.js`:
    1. `useAppStore.js` exposes reactive `stats`, and `sanitize_runtime_contracts` rewrites `store?.stats?.<entity>`
       to `(store?.records?.<entity>?.length ?? store?.stats?.<entity> ?? 0)`.
    2. `_preserve_seed_and_required_exports` restores any dropped `seedData.js` exports after LLM edits.
    3. Offline/local count-fix modification repairs `DashboardPage.jsx` + `useAppStore.js` cleanly.
    4. Empty `entities` in LLM spec payload auto-synthesizes entities so `include_backend` stays True.
    """
    from app.services.ai_provider import UnconfiguredAIProvider
    from app.services.code_validator import sanitize_runtime_contracts
    from app.services.modification_engine import _preserve_seed_and_required_exports, modify_project_files_async
    from app.services.project_memory import analyze_change_impact
    from app.services.prompt_analyzer import _normalize_llm_spec_payload, analyze_prompt_requirements_async

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Student Management System with Admin and Teacher roles, students, courses, attendance.",
            provider=UnconfiguredAIProvider(),
        )
    )
    files = synthesize_project_from_spec(spec)
    assert "stats," in files["src/hooks/useAppStore.js"]

    # Simulate legacy DashboardPage referencing `store?.stats?.students || 0` and legacy `useAppStore.js` without `stats`
    files["src/pages/DashboardPage.jsx"] = (
        "import React from 'react';\n"
        "export default function DashboardPage({ store = {} }) {\n"
        "  return <div><span>{store?.stats?.students || 0}</span></div>;\n"
        "}\n"
    )
    files["src/hooks/useAppStore.js"] = files["src/hooks/useAppStore.js"].replace("    stats,\n", "")

    sanitized_dash, notes = sanitize_runtime_contracts(files["src/pages/DashboardPage.jsx"])
    assert "store?.records?.students?.length" in sanitized_dash
    # Idempotency check
    sanitized_twice, _ = sanitize_runtime_contracts(sanitized_dash)
    assert sanitized_twice == sanitized_dash

    ins = "bro in the dashboard the the count of students and courses and attendence are showing always 0 but there are 3 students"
    imp = analyze_change_impact(files, ins, spec=spec)
    assert "src/pages/DashboardPage.jsx" in imp["candidate_files"]
    assert "src/hooks/useAppStore.js" in imp["candidate_files"]

    # Verify export restoration when an LLM overwrites `seedData.js` dropping APP_SPEC/ROLES/SEED_RECORDS
    class _SeedTruncatingLLM(BaseAIProvider):
        provider_name = "local_llm"
        model_name = "mock-trunc-local"
        is_llm = True

        async def generate(self, prompt: str, system_prompt: str | None = None, temperature: float = 0.2) -> str:
            return "{}"

        async def generate_json(self, prompt: str, system_prompt: str | None = None, schema_model=None, temperature: float = 0.2, max_retries: int | None = None):
            return {
                "summary": "Fixed seed and dashboard counts",
                "modified_files": {
                    "src/data/seedData.js": "export const ENTITY_SCHEMAS = {};\n",
                    "src/pages/DashboardPage.jsx": (
                        "import React from 'react';\n"
                        "export default function DashboardPage({ store = {} }) {\n"
                        "  return <div>{Array.isArray(store?.records?.students) ? store.records.students.length : 0}</div>;\n"
                        "}\n"
                    ),
                },
            }

        async def stream_generate(self, prompt: str, system_prompt: str | None = None, temperature: float = 0.2):
            yield "ok"

    updated, modified_paths, _ = asyncio.run(
        modify_project_files_async(files, ins, spec=spec, provider=_SeedTruncatingLLM())
    )
    assert "APP_SPEC" in updated["src/data/seedData.js"]
    assert "ROLES" in updated["src/data/seedData.js"]
    assert "SEED_RECORDS" in updated["src/data/seedData.js"]
    assert validate_project_files(updated)["valid"] is True

    # Also verify empty `entities` in LLM spec auto-synthesizes entities
    norm = _normalize_llm_spec_payload(
        {
            "brand_name": "CampusPro",
            "backend_stack": "node-express",
            "database_type": "mongodb",
            "roles": ["Admin"],
            "pages": [{"name": "Dashboard", "route": "/dashboard"}, {"name": "Students", "route": "/students"}],
            "entities": [],
        },
        "Build a Student Management System with React and Node.js",
        strict_layout=True,
    )
    assert len(norm["entities"]) >= 1
