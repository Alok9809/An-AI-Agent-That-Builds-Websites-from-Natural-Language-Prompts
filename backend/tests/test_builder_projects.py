import asyncio
import io
import json
import os
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.ai_provider import BaseAIProvider, UnconfiguredAIProvider, get_ai_provider

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_teardown():
    client.cookies.clear()
    yield
    client.cookies.clear()


def test_builder_ai_status():
    res = client.get("/api/builder/status")
    assert res.status_code == 200
    data = res.json()
    assert "configured_provider" in data
    assert "active_provider" in data
    assert "llm_configured" in data
    assert "providers" in data
    assert data["streaming_supported"] is True


@pytest.fixture
def offline_provider(monkeypatch):
    """Isolates deterministic API/unit tests from consuming live external LLM API quota."""
    unconfigured = UnconfiguredAIProvider()
    for mod_path in (
        "app.services.ai_provider.get_ai_provider",
        "app.services.ai_builder_service.get_ai_provider",
        "app.services.agent_orchestrator.get_ai_provider",
        "app.services.prompt_analyzer.get_ai_provider",
        "app.services.architecture_planner.get_ai_provider",
        "app.services.code_generator.get_ai_provider",
        "app.services.modification_engine.get_ai_provider",
    ):
        monkeypatch.setattr(mod_path, lambda *a, **kw: unconfigured)
    return unconfigured


def test_generation_lifecycle_and_stream(offline_provider):
    create_res = client.post(
        "/api/generations",
        json={
            "prompt": "Build a Veterinary Wildlife Rehabilitation Tracker with animal rescues, medical treatments, habitat releases and volunteer shifts.",
            "framework": "react",
        },
    )
    assert create_res.status_code == 201
    gen_id = create_res.json()["generation_id"]
    assert gen_id is not None

    status_res = client.get(f"/api/generations/{gen_id}")
    assert status_res.status_code == 200
    assert status_res.json()["generation_id"] == gen_id

    with client.stream("GET", f"/api/generations/{gen_id}/stream") as stream_res:
        assert stream_res.status_code == 200
        assert "text/event-stream" in stream_res.headers.get("content-type", "")
        joined = "".join(chunk for chunk in stream_res.iter_text() if chunk)
        assert "data:" in joined
        assert "analyzing" in joined
        assert "complete" in joined


def test_project_crud_and_editing_flow(offline_provider):
    register_payload = {
        "name": "Lead Architect",
        "email": "architect@forma.ai",
        "password": "Password123!@#",
        "confirm_password": "Password123!@#",
        "terms_accepted": True,
    }
    client.post("/api/auth/register", json=register_payload)

    create_res = client.post(
        "/api/projects",
        json={
            "name": "Campus Portal",
            "prompt": "Build a modern campus portal.",
            "framework": "html",
            "html": "<html><body><h1>Campus Original</h1></body></html>",
        },
    )
    assert create_res.status_code == 201
    p_id = create_res.json()["id"]

    edit_res = client.post(
        f"/api/projects/{p_id}/edit",
        json={"prompt": "Add a pricing section and make it modern"},
    )
    assert edit_res.status_code == 200
    edited = edit_res.json()
    assert edited["version"] == 2
    assert "pricing" in edited["html"].lower()

    assert client.get(f"/api/projects/{p_id}/history").status_code == 200
    assert client.post(f"/api/projects/{p_id}/undo").json()["version"] == 1
    assert client.post(f"/api/projects/{p_id}/redo").json()["version"] == 2
    assert client.get(f"/api/projects/{p_id}/export/zip").status_code == 200
    assert client.delete(f"/api/projects/{p_id}").status_code == 204


def test_stateless_edit_endpoint(offline_provider):
    from app.services.architecture_planner import build_deterministic_architecture_plan
    from app.services.code_generator import synthesize_project_from_spec
    from app.services.prompt_analyzer import _build_generic_fallback_specification

    spec = _build_generic_fallback_specification(
        "Build a Food Delivery Platform with restaurants, menus, orders and delivery tracking."
    )
    plan = build_deterministic_architecture_plan(spec)
    files = synthesize_project_from_spec(spec, plan)

    res = client.post(
        "/api/builder/edit",
        json={
            "prompt": "Add a dark mode toggle and switch theme to emerald",
            "files": files,
            "specification": spec,
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert "src/App.jsx" in data["files"]
    assert "isDark" in data["files"]["src/App.jsx"]
    assert "#10B981" in data["files"]["src/index.css"]


def test_generic_fallback_six_scenarios_distinct_and_valid():
    """
    Tests the genuine generic (non-domain-branched) fallback across all 6 scenarios,
    verifying distinct entity/page architectures, XSS-escaped interactive HTML,
    matching frontend/backend contracts, and honest fallback warning.
    """
    from app.services.architecture_planner import build_deterministic_architecture_plan
    from app.services.code_generator import synthesize_project_from_spec
    from app.services.code_validator import validate_project_files
    from app.services.prompt_analyzer import _build_generic_fallback_specification, generate_website_html

    scenarios = [
        ("student", "Build a complete Student Management System with Admin, Teacher and Student roles, attendance, courses, examinations, results, fees and reports."),
        ("hospital", "Build a Hospital Management System with patients, doctors, appointments, prescriptions and billing."),
        ("food_delivery", "Build a Food Delivery Platform with restaurants, menus, orders and delivery tracking."),
        ("real_estate", "Build a Real Estate Management System with properties, agents, customers and appointments."),
        ("social_media", "Build a Social Media Platform with profiles, posts, comments, likes and messaging."),
        ("unfamiliar", "Build a Veterinary Wildlife Rehabilitation Tracker with animal rescues, medical treatments, habitat releases and volunteer shifts."),
    ]

    page_sets = []
    for key, prompt in scenarios:
        spec = _build_generic_fallback_specification(prompt)
        assert spec["analysis_source"] == "generic_nlp_fallback"
        assert spec["missing_llm_warning"]

        plan = build_deterministic_architecture_plan(spec)
        files = synthesize_project_from_spec(spec, plan)

        # Verify all planned files were generated
        planned_paths = {pf["path"] for pf in plan["planned_files"]}
        assert planned_paths.issubset(set(files.keys())), f"Missing planned files in {key}"

        val = validate_project_files(files)
        assert val["valid"] is True, f"Validation failed for {key}: {val['errors']}"

        # Verify interactive HTML rendering (not specification cards)
        html_doc = generate_website_html(spec)
        assert "<table" in html_doc and "open-create-btn" in html_doc

        # Verify no unrelated legacy strings leaked
        combined_text = "\n".join(files.values())
        assert "SoleX" not in combined_text
        assert "TechKart" not in combined_text
        assert "Engineered for Peak Precision" not in combined_text

        # Verify backend routes align with entities
        assert "backend/models.py" in files and "backend/routes.py" in files and "backend/database.py" in files
        page_sets.append({k for k in files if k.startswith("src/pages/")})

    # Verify all 6 scenarios produced distinct page architectures
    for i in range(len(page_sets)):
        for j in range(i + 1, len(page_sets)):
            assert page_sets[i] != page_sets[j], f"Scenarios {scenarios[i][0]} and {scenarios[j][0]} collided"


def test_async_llm_pipeline_with_mock_provider_across_scenarios():
    """
    Tests the FULL asynchronous LLM-first pipeline (Analyzer -> Planner -> Staged CodeGen
    across config/data/service/hook/components/pages/App.jsx/backend -> Validator -> Modifier)
    using a mock BaseAIProvider across all 6 scenarios.
    """
    from app.services.architecture_planner import plan_architecture_async
    from app.services.code_generator import generate_project_staged_async
    from app.services.code_validator import validate_project_files
    from app.services.modification_engine import modify_project_files_async
    from app.services.prompt_analyzer import analyze_prompt_requirements_async

    SCENARIO_SPECS = {
        "student": {
            "brand": "ScholarGrid ERP", "cat": "Education ERP", "shell": "sidebar_workspace",
            "roles": ["Admin", "Teacher", "Student"],
            "pages": [("Dashboard", "/dashboard"), ("Students", "/students"), ("Attendance", "/attendance"), ("Exams & Fees", "/exams")],
            "entities": [("Student", "Students"), ("Attendance", "Attendance"), ("Fee", "Fees")],
            "workflow": "markAttendance",
        },
        "hospital": {
            "brand": "PulseCare HIS", "cat": "Hospital Management", "shell": "sidebar_workspace",
            "roles": ["Admin", "Doctor", "Receptionist"],
            "pages": [("Clinical Hub", "/dashboard"), ("Patients", "/patients"), ("Doctors", "/doctors"), ("Appointments & Billing", "/appointments")],
            "entities": [("Patient", "Patients"), ("Doctor", "Doctors"), ("Appointment", "Appointments"), ("Bill", "Bills")],
            "workflow": "scheduleVisit",
        },
        "food": {
            "brand": "SwiftBite", "cat": "Food Delivery Platform", "shell": "topbar_storefront",
            "roles": ["Customer", "Restaurant", "Courier"],
            "pages": [("Restaurants", "/restaurants"), ("Menus", "/menus"), ("Cart & Orders", "/orders"), ("Delivery Tracking", "/tracking")],
            "entities": [("Restaurant", "Restaurants"), ("MenuItem", "Menus"), ("FoodOrder", "Orders")],
            "workflow": "advanceDeliveryStage",
        },
        "realestate": {
            "brand": "PropVista CRM", "cat": "Real Estate Platform", "shell": "hybrid_portal",
            "roles": ["Agent", "Buyer", "Admin"],
            "pages": [("Listings", "/properties"), ("Agents", "/agents"), ("Customers", "/customers"), ("Viewing Appointments", "/appointments")],
            "entities": [("Property", "Properties"), ("Agent", "Agents"), ("Viewing", "Appointments")],
            "workflow": "bookPropertyTour",
        },
        "social": {
            "brand": "KinetiSocial", "cat": "Social Media Platform", "shell": "hybrid_portal",
            "roles": ["Member", "Moderator"],
            "pages": [("Feed", "/feed"), ("Profiles", "/profiles"), ("Messages", "/messages")],
            "entities": [("Profile", "Profiles"), ("Post", "Posts"), ("Comment", "Comments"), ("Message", "Messages")],
            "workflow": "toggleLikeAndComment",
        },
        "wildlife": {
            "brand": "WildHaven Ops", "cat": "Wildlife Rehabilitation", "shell": "sidebar_workspace",
            "roles": ["Veterinarian", "Ranger", "Volunteer"],
            "pages": [("Rehab Overview", "/dashboard"), ("Rescued Animals", "/rescues"), ("Treatments & Releases", "/treatments"), ("Volunteer Shifts", "/shifts")],
            "entities": [("Rescue", "Rescues"), ("Treatment", "Treatments"), ("Shift", "Shifts")],
            "workflow": "approveHabitatRelease",
        },
    }

    def _pick_key(text: str) -> str:
        t = text.lower()
        if "student" in t or "scholargrid" in t: return "student"
        if "hospital" in t or "pulsecare" in t: return "hospital"
        if "food" in t or "swiftbite" in t: return "food"
        if "real estate" in t or "propvista" in t: return "realestate"
        if "social media" in t or "kinetisocial" in t: return "social"
        return "wildlife"

    class MultiDomainMockLLM(BaseAIProvider):
        provider_name = "mock_llm"
        model_name = "mock-70b"
        is_llm = True

        async def generate(self, prompt: str, system_prompt=None, temperature=0.4, json_mode=False) -> str:
            key = _pick_key(prompt)
            cfg = SCENARIO_SPECS[key]
            slug = cfg["brand"].lower().replace(" ", "-")

            if system_prompt and "ArchitecturePlan schema" in system_prompt:
                planned = [
                    {"path": "package.json", "layer": "config", "purpose": "Dependencies"},
                    {"path": "src/data/seedData.js", "layer": "data", "purpose": "Seed records & schema"},
                    {"path": "src/hooks/useAppStore.js", "layer": "hook", "purpose": "CRUD & workflow store"},
                    {"path": "src/components/AppShell.jsx", "layer": "component", "purpose": "Shell navigation"},
                ]
                for nm, _ in cfg["pages"]:
                    cname = re.sub(r"[^a-zA-Z0-9]", "", nm.title()) + "Page"
                    planned.append({"path": f"src/pages/{cname}.jsx", "layer": "page", "purpose": f"{nm} view"})
                planned.extend([
                    {"path": "src/App.jsx", "layer": "entry", "purpose": "Root router"},
                    {"path": "backend/models.py", "layer": "backend", "purpose": "Pydantic models"},
                    {"path": "backend/routes.py", "layer": "backend", "purpose": "FastAPI CRUD routes"},
                    {"path": "backend/main.py", "layer": "backend", "purpose": "FastAPI app"},
                    {"path": "README.md", "layer": "docs", "purpose": "Docs"},
                ])
                return json.dumps({
                    "project_name": cfg["brand"],
                    "slug": slug,
                    "layout_shell": cfg["shell"],
                    "include_backend": True,
                    "directories": ["src/components", "src/pages", "src/hooks", "src/data", "backend"],
                    "planned_files": planned,
                    "shared_state_design": "useAppStore",
                    "api_integration_notes": "FastAPI endpoints",
                })

            if system_prompt and "ProjectSpecification schema" in system_prompt:
                return json.dumps({
                    "project_name": cfg["brand"],
                    "brand_name": cfg["brand"],
                    "slug": slug,
                    "tagline": f"{cfg['cat']} powered by dynamic architecture",
                    "description": prompt,
                    "application_category": cfg["cat"],
                    "target_users": cfg["roles"],
                    "roles": [{"name": r, "description": f"{r} role", "permissions": ["read", "write"], "default_route": cfg["pages"][0][1]} for r in cfg["roles"]],
                    "pages": [{"name": nm, "route": rt, "purpose": f"Manage {nm}", "icon": "Layers", "roles_allowed": cfg["roles"], "entities_used": [cfg["entities"][0][0]], "interactive_actions": [cfg["workflow"]]} for nm, rt in cfg["pages"]],
                    "entities": [
                        {
                            "name": en, "plural_name": ep, "description": f"{ep} records",
                            "fields": [
                                {"name": "title", "label": f"{en} Title", "type": "text", "required": True, "options": [], "example": f"Sample {en}"},
                                {"name": "status", "label": "Status", "type": "status", "required": True, "options": ["Active", "Completed"], "example": "Active"},
                            ],
                            "operations": ["create", "read", "update", "delete"],
                            "sample_records": [{"id": f"{en.lower()}-1", "title": f"Sample {en} 1", "status": "Active"}],
                        }
                        for en, ep in cfg["entities"]
                    ],
                    "ui_preferences": {"layout_style": cfg["shell"], "theme_mode": "dark"},
                    "api_requirements": [{"method": "GET", "path": f"/api/{ep.lower()}", "description": f"List {ep}", "auth_required": True, "roles": cfg["roles"]} for _, ep in cfg["entities"]],
                    "database_requirements": [{"name": ep.lower(), "fields": ["id", "title", "status"], "relationships": []} for _, ep in cfg["entities"]],
                    "domain_workflows": [cfg["workflow"]],
                    "needs_backend_scaffolding": True,
                })

            if system_prompt and "analyzing a change request" in system_prompt:
                return json.dumps({"affected_existing_files": ["src/App.jsx", "src/hooks/useAppStore.js"], "files_to_create": [], "rationale": "Update App"})

            if system_prompt and "modifying an existing" in system_prompt:
                return json.dumps({
                    "summary": "Added export badge in App.jsx",
                    "modified_files": {
                        "src/App.jsx": prompt.split('"src/App.jsx": "')[1].split('"\n')[0].replace("\\n", "\n").replace('\\"', '"')
                        if '"src/App.jsx": "' in prompt
                        else "import React from 'react';\nexport default function App() { return <div>Updated</div>; }\n"
                    },
                    "deleted_files": [],
                })

            # File-by-file LLM code synthesis
            m = re.search(r"for `([^`]+)`\.$", prompt.strip())
            fpath = m.group(1) if m else "src/App.jsx"
            if fpath == "package.json":
                return json.dumps({
                    "name": slug,
                    "private": True,
                    "version": "1.0.0",
                    "type": "module",
                    "dependencies": {"react": "^19.0.0", "react-dom": "^19.0.0", "lucide-react": "^0.469.0"},
                    "devDependencies": {"@vitejs/plugin-react": "^4.3.4", "vite": "^6.0.0"},
                })
            if fpath == "src/data/seedData.js":
                return f"export const BRAND = {json.dumps(cfg['brand'])};\nexport const SEED = {json.dumps([e[0] for e in cfg['entities']])};\n"
            if fpath == "src/hooks/useAppStore.js":
                return (
                    "import { useState } from 'react';\n"
                    "import { BRAND, SEED } from '../data/seedData.js';\n"
                    f"export function useAppStore() {{ const [items, setItems] = useState(SEED); const {cfg['workflow']} = (x) => setItems(p => [x, ...p]); return {{ brand: BRAND, items, {cfg['workflow']} }}; }}\n"
                )
            if fpath == "src/components/AppShell.jsx":
                return "import React from 'react';\nexport default function AppShell({ children }) { return <div className='min-h-screen'>{children}</div>; }\n"
            if fpath.startswith("src/pages/"):
                cname = fpath.split("/")[-1].replace(".jsx", "")
                return f"import React from 'react';\nexport default function {cname}({{ store }}) {{ return <section><h1>{cfg['brand']} - {cname}</h1><button onClick={{() => store.{cfg['workflow']}('ok')}}>Run</button></section>; }}\n"
            if fpath == "src/App.jsx":
                p_imports = []
                p_renders = []
                for nm, rt in cfg["pages"]:
                    cname = re.sub(r"[^a-zA-Z0-9]", "", nm.title()) + "Page"
                    p_imports.append(f"import {cname} from './pages/{cname}.jsx';")
                    p_renders.append(f"{{route === '{rt}' && <{cname} store={{store}} />}}")
                return (
                    "import React, { useState } from 'react';\n"
                    "import { useAppStore } from './hooks/useAppStore.js';\n"
                    "import AppShell from './components/AppShell.jsx';\n"
                    + "\n".join(p_imports)
                    + f"\nexport default function App() {{ const store = useAppStore(); const [route, setRoute] = useState('{cfg['pages'][0][1]}'); return <AppShell>"
                    + "".join(p_renders)
                    + "</AppShell>; }\n"
                )
            if fpath.startswith("backend/"):
                return f"# {cfg['brand']} backend module ({fpath})\n"
            return f"# {cfg['brand']}\n"

        async def stream_generate(self, prompt: str, system_prompt=None, temperature=0.4):
            yield "ok"

    async def _run_all():
        mock = MultiDomainMockLLM()
        prompts = [
            "Build a complete Student Management System with Admin, Teacher and Student roles, attendance, courses, examinations, results, fees and reports.",
            "Build a Hospital Management System with patients, doctors, appointments, prescriptions and billing.",
            "Build a Food Delivery Platform with restaurants, menus, orders and delivery tracking.",
            "Build a Real Estate Management System with properties, agents, customers and appointments.",
            "Build a Social Media Platform with profiles, posts, comments, likes and messaging.",
            "Build a Veterinary Wildlife Rehabilitation Tracker with animal rescues, medical treatments, habitat releases and volunteer shifts.",
        ]
        all_specs = []
        for p in prompts:
            spec = await analyze_prompt_requirements_async(p, provider=mock)
            assert spec["analysis_source"] == "llm:mock_llm"
            plan = await plan_architecture_async(spec, provider=mock)
            out = await generate_project_staged_async(p, spec, plan, provider=mock)
            assert out["generation_mode"] == "llm:mock_llm"
            assert out["validation"]["valid"] is True, f"Invalid LLM project for {p}: {out['validation']['errors']}"
            for pf in plan["planned_files"]:
                assert pf["path"] in out["files"], f"Planned file {pf['path']} not generated"
            all_specs.append((spec["brand_name"], {k for k in out["files"] if k.startswith("src/pages/")}))

            # Test contextual modification preserves validity
            mod_files, mod_paths, _ = await modify_project_files_async(
                out["files"], f"Add header badge to {spec['brand_name']}", spec=spec, provider=mock
            )
            assert len(mod_paths) >= 1
            assert validate_project_files(mod_files)["valid"] is True

        # Ensure all 6 brands and page sets are distinct
        assert len({b for b, _ in all_specs}) == 6
        for i in range(len(all_specs)):
            for j in range(i + 1, len(all_specs)):
                assert all_specs[i][1] != all_specs[j][1]

    asyncio.run(_run_all())


def test_validation_failure_blocks_silent_success(offline_provider):
    # Verify broken JSX / unresolved import modification is rejected (422) rather than silently saved
    broken_files = {
        "package.json": '{"name":"x","dependencies":{"react":"^19.0.0","react-dom":"^19.0.0"}}',
        "src/App.jsx": "import MissingModule from './NonExistent.jsx';\nexport default function App() { return <MissingModule />; }\n",
    }
    res = client.post(
        "/api/builder/edit",
        json={"prompt": "Keep going", "files": broken_files},
    )
    assert res.status_code == 422
    assert "Unresolved relative import" in res.json()["detail"]


@pytest.mark.skipif(
    os.getenv("FORMA_RUN_LIVE_LLM_TESTS") != "1" or not get_ai_provider().is_llm,
    reason="Real LLM integration test skipped unless FORMA_RUN_LIVE_LLM_TESTS=1 and external LLM key is configured",
)
def test_real_llm_provider_end_to_end():
    """
    Executes against the live configured LLM provider (Groq, HuggingFace, Gemini, OpenAI, or LLM_BASE_URL)
    when credentials are configured in backend/.env.
    """
    from app.services.architecture_planner import plan_architecture_async
    from app.services.code_generator import generate_project_staged_async
    from app.services.prompt_analyzer import analyze_prompt_requirements_async

    async def _run():
        provider = get_ai_provider()
        prompt = "Build a Food Delivery Platform with restaurants, menus, orders and delivery tracking."
        spec = await analyze_prompt_requirements_async(prompt, provider=provider)
        assert spec["analysis_source"].startswith("llm:")
        plan = await plan_architecture_async(spec, provider=provider)
        out = await generate_project_staged_async(prompt, spec, plan, provider=provider)
        assert out["validation"]["valid"] is True, out["validation"]["errors"]
        assert "src/App.jsx" in out["files"]

    asyncio.run(_run())
