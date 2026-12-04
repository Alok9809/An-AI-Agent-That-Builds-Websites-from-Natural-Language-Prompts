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


