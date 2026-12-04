import asyncio
import io
import json
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.rate_limiter import rate_limiter
from app.main import app
from app.services.ai_provider import (
    BaseAIProvider,
    LocalOllamaProvider,
    UnconfiguredAIProvider,
    get_ai_provider,
    strip_think_tags,
)
from app.services.architecture_planner import plan_architecture_async
from app.services.code_generator import generate_project_staged_async, synthesize_project_from_spec
from app.services.code_validator import validate_project_files
from app.services.debugging_loop import run_autonomous_debug_loop
from app.services.modification_engine import modify_project_files_async
from app.services.project_memory import analyze_change_impact, build_project_index, select_token_budget_context
from app.services.prompt_analyzer import analyze_prompt_requirements_async
from app.services.sandbox_runner import build_sanitized_env
from app.services.workspace_manager import WorkspaceManager, WorkspaceSecurityError, validate_relative_path

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clean_auth_rate_limits():
    client.cookies.clear()
    rate_limiter.clear()
    yield
    client.cookies.clear()


def test_strip_think_tags_handles_qwen3_reasoning():
    raw = "<think>Let me analyze the architecture first.</think>\n```json\n{\"ok\": true}\n```"
    cleaned = strip_think_tags(raw)
    assert "<think>" not in cleaned
    assert '{"ok": true}' in cleaned


def test_local_llm_provider_isolation_never_falls_back_to_cloud(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "local_llm")
    monkeypatch.setattr(settings, "LLM_BASE_URL", None)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_fake_test_key")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza_fake_test_key")
    # Setting AI_PROVIDER=local_llm with empty LLM_BASE_URL defaults to localhost Ollama and NEVER selects Groq/Gemini
    prov = get_ai_provider()
    assert isinstance(prov, LocalOllamaProvider)
    assert prov.provider_name == "local_llm"
    assert prov.v1_base_url == "http://localhost:11434/v1"

    # Explicit unknown/disabled mode returns UnconfiguredAIProvider rather than leaking to cloud providers
    bad = get_ai_provider(preferred="nonexistent_provider")
    assert isinstance(bad, UnconfiguredAIProvider)


def test_ollama_normalization_and_model_selection(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "LLM_LOCAL_MODEL", "qwen3:8b")
    prov = get_ai_provider()
    assert isinstance(prov, LocalOllamaProvider)
    assert prov.model_name == "qwen3:8b"
    assert prov.v1_base_url == "http://127.0.0.1:11434/v1"
    assert prov.tags_url == "http://127.0.0.1:11434/api/tags"


def test_workspace_security_blocks_traversal_and_protected_paths(tmp_path):
    wm = WorkspaceManager(base_dir=str(tmp_path))
    for bad in ("../escape.txt", "src/../../outside.js", "C:\\Windows\\win.ini", "/etc/passwd", ".env", ".git/config", "a\x00b"):
        with pytest.raises(WorkspaceSecurityError):
            validate_relative_path(bad)
        with pytest.raises(WorkspaceSecurityError):
            wm.resolve_safe_path("proj-sec", bad)


def test_workspace_structured_file_operations_and_git_checkpoint(tmp_path):
    wm = WorkspaceManager(base_dir=str(tmp_path))
    res = wm.apply_operations("proj-ops", [
        {"operation": "create_directory", "path": "src/pages"},
        {"operation": "create_file", "path": "src/App.jsx", "content": "export default function App(){return null;}"},
        {"operation": "create_file", "path": "src/Old.jsx", "content": "old"},
        {"operation": "update_file", "path": "src/App.jsx", "content": "export default function App(){return <main />; }"},
        {"operation": "rename_file", "path": "src/Old.jsx", "new_path": "src/Renamed.jsx"},
    ])
    assert res["success"] is True
    files = wm.read_files("proj-ops")
    assert "src/App.jsx" in files
    assert "<main />" in files["src/App.jsx"]
    assert "src/Renamed.jsx" in files
    assert "src/Old.jsx" not in files

    del_res = wm.apply_operations("proj-ops", [{"operation": "delete_file", "path": "src/Renamed.jsx"}])
    assert del_res["success"] is True
    assert "src/Renamed.jsx" not in wm.read_files("proj-ops")

    chk = wm.create_git_checkpoint("proj-ops", "Initial verified snapshot")
    assert "commit" in chk


def test_sandbox_sanitized_env_strips_host_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini")
    monkeypatch.setenv("SESSION_SECRET", "secret-session")
    monkeypatch.setenv("MONGODB_URI", "secret-mongo")
    env = build_sanitized_env({"PORT": "8123"})
    assert env["PORT"] == "8123"
    assert "GEMINI_API_KEY" not in env
    assert "SESSION_SECRET" not in env
    assert "MONGODB_URI" not in env


def test_stack_detection_portfolio_vs_node_express_vs_inventory(monkeypatch):
    offline = UnconfiguredAIProvider()

    async def _run():
        # Test A: Simple frontend portfolio -> no unnecessary backend
        spec_a = await analyze_prompt_requirements_async(
            "Build a modern responsive personal portfolio website with home, about, projects and contact sections.",
            provider=offline,
        )
        assert spec_a["backend_stack"] == "none"
        assert spec_a["needs_backend_scaffolding"] is False
        plan_a = await plan_architecture_async(spec_a, provider=offline)
        assert plan_a["include_backend"] is False
        files_a = synthesize_project_from_spec(spec_a, plan_a)
        assert not any(p.startswith("backend/") for p in files_a)
        assert validate_project_files(files_a)["valid"] is True

        # Test B: Full-stack Student Management System with React + Node.js + Express + MongoDB
        spec_b = await analyze_prompt_requirements_async(
            "Build a complete Student Management System using React, Tailwind CSS, Node.js, Express.js and MongoDB. Include admin login, student CRUD, search, filters, pagination and dashboard analytics.",
            provider=offline,
        )
        assert spec_b["frontend_stack"] == "react-vite"
        assert spec_b["backend_stack"] == "node-express"
        assert spec_b["database_type"] == "mongodb"
        plan_b = await plan_architecture_async(spec_b, provider=offline)
        assert plan_b["include_backend"] is True
        files_b = synthesize_project_from_spec(spec_b, plan_b)
        for req_path in (
            "package.json",
            "src/App.jsx",
            "backend/package.json",
            "backend/server.js",
            "backend/src/routes/api.js",
            "backend/src/middleware/auth.js",
            "backend/src/config/db.js",
            "backend/tests/health.test.js",
        ):
            assert req_path in files_b, f"Missing Express file: {req_path}"
        assert validate_project_files(files_b)["valid"] is True

        # Test E: Completely different domain (Inventory) with PostgreSQL
        spec_e = await analyze_prompt_requirements_async(
            "Build a full-stack inventory management platform using Node.js Express and PostgreSQL.",
            provider=offline,
        )
        assert spec_e["backend_stack"] == "node-express"
        assert spec_e["database_type"] == "postgresql"
        assert {e["name"] for e in spec_e["entities"]} != {e["name"] for e in spec_b["entities"]}

    asyncio.run(_run())


def test_project_memory_token_budget_and_incremental_edit():
    offline = UnconfiguredAIProvider()

    async def _run():
        spec = await analyze_prompt_requirements_async(
            "Build a complete Student Management System using React, Node.js, Express.js and MongoDB.",
            provider=offline,
        )
        files = synthesize_project_from_spec(spec)
        index = build_project_index(files, spec=spec)
        assert index["file_count"] == len(files)

        impact = analyze_change_impact(files, "Change the sidebar color to emerald")
        assert impact["needs_styles"] is True
        assert "src/index.css" in impact["candidate_files"]

        selected, summary = select_token_budget_context(files, "Change the sidebar color to emerald", max_chars=9000)
        assert summary["used_chars"] <= 9000
        assert "src/index.css" in selected

        # Incremental modification preserves backend and updates theme cleanly
        updated, mod_paths, _ = await modify_project_files_async(
            files, "Switch theme to emerald and add a dark mode toggle", spec=spec, provider=offline
        )
        assert len(mod_paths) >= 1
        assert "backend/server.js" in updated
        assert validate_project_files(updated)["valid"] is True

    asyncio.run(_run())


def test_autonomous_debugging_loop_repairs_broken_file_and_verifies(tmp_path, monkeypatch):
    from app.services import debugging_loop, workspace_manager as wm_mod

    local_wm = WorkspaceManager(base_dir=str(tmp_path))
    monkeypatch.setattr(debugging_loop, "workspace_manager", local_wm)
    monkeypatch.setattr(wm_mod, "workspace_manager", local_wm)

    class MockRepairLLM(BaseAIProvider):
        provider_name = "mock_debugger"
        model_name = "mock-qwen3:8b"
        is_llm = True

        async def generate(self, prompt: str, system_prompt=None, temperature=0.1, json_mode=False) -> str:
            return (
                "import React from 'react';\n"
                "export default function App() { return <main className='p-6'>Repaired App</main>; }\n"
            )

        async def stream_generate(self, prompt: str, system_prompt=None, temperature=0.1):
            yield "ok"

    broken_files = {
        "package.json": '{"name":"repair-demo","dependencies":{"react":"^19.0.0","react-dom":"^19.0.0"}}',
        "index.html": "<!DOCTYPE html><html><body><div id='root'></div></body></html>",
        "src/App.jsx": "import React from 'react';\nexport default function App() { return <main>Broken;\n",
    }

    async def _run():
        res = await run_autonomous_debug_loop(
            project_id="dbg-test-1",
            files=broken_files,
            provider=MockRepairLLM(),
            run_live_build=False,
            max_iterations=2,
        )
        assert res["success"] is True
        assert res["iterations"] == 1
        assert res["validation"]["valid"] is True
        assert "Repaired App" in local_wm.read_files("dbg-test-1")["src/App.jsx"]

    asyncio.run(_run())


def test_export_zip_excludes_secrets_and_validates_archive():
    client.post(
        "/api/auth/register",
        json={
            "name": "Zip Auditor",
            "email": "zipauditor@forma.ai",
            "password": "Password123!@#",
            "confirm_password": "Password123!@#",
            "terms_accepted": True,
        },
    )
    create_res = client.post(
        "/api/projects",
        json={
            "name": "Clean Export App",
            "prompt": "Build an Inventory Platform",
            "framework": "react",
            "files": {
                "package.json": '{"name":"demo","dependencies":{"react":"^19.0.0"}}',
                "src/App.jsx": "export default function App(){return null}",
                ".env": "SECRET_KEY=MUST_NOT_LEAK",
                "backend/.env": "DB_PASS=MUST_NOT_LEAK",
                "node_modules/fake/index.js": "bad",
                "backend/.env.example": "DATABASE_URL=",
            },
        },
    )
    assert create_res.status_code == 201
    p_id = create_res.json()["id"]

    zip_res = client.get(f"/api/projects/{p_id}/export/zip")
    assert zip_res.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(zip_res.content))
    names = zf.namelist()
    assert "package.json" in names
    assert "src/App.jsx" in names
    assert "backend/.env.example" in names
    assert ".env" not in names
    assert "backend/.env" not in names
    assert not any("node_modules" in n for n in names)


def test_workspace_rest_api_and_generation_cancel():
    # Generation start + explicit cancel
    gen_res = client.post(
        "/api/generations",
        json={"prompt": "Build a CRM platform", "framework": "react"},
    )
    assert gen_res.status_code == 201
    gen_id = gen_res.json()["generation_id"]
    cancel_res = client.post(f"/api/generations/{gen_id}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    # Workspace sync + file read + operations
    sync_res = client.post(
        "/api/workspaces/ws-api-check/sync",
        json={"files": {"README.md": "# Hello Workspace\n"}},
    )
    assert sync_res.status_code == 200
    assert sync_res.json()["success"] is True

    files_res = client.get("/api/workspaces/ws-api-check/files")
    assert files_res.status_code == 200
    assert "README.md" in files_res.json()["files"]

    status_res = client.get("/api/workspaces/ws-api-check/status")
    assert status_res.status_code == 200
    assert status_res.json()["workspace_exists"] is True


def test_json_extractor_repairs_trailing_comma_and_truncated_json():
    from app.services.ai_provider import extract_json_from_text

    # Unclosed trailing <think> block after valid JSON
    after_valid = '{"project_name": "Avon Namkeen", "pages": ["Inventory"]}\n<think>unclosed reasoning'
    parsed1 = extract_json_from_text(after_valid)
    assert parsed1["project_name"] == "Avon Namkeen"

    # Trailing comma inside JSON object/array
    trailing_comma = '{"project_name": "CRM Pro", "pages": ["Leads", "Deals",],}'
    parsed2 = extract_json_from_text(trailing_comma)
    assert parsed2["project_name"] == "CRM Pro"
    assert parsed2["pages"] == ["Leads", "Deals"]

    # Slightly truncated object missing final closing brace
    truncated = '{"project_name": "ShopHub", "features": ["Cart", "Orders"]'
    parsed3 = extract_json_from_text(truncated)
    assert parsed3["project_name"] == "ShopHub"
    assert parsed3["features"] == ["Cart", "Orders"]


def test_mongodb_tls_drop_mid_stream_fails_over_cleanly_without_breaking_generation(monkeypatch):
    from pymongo.errors import AutoReconnect
    from app.db.mongodb import MongoDBManager, InMemoryAsyncCollection
    from app.services.ai_builder_service import ai_builder_service
    from app.services.ai_provider import UnconfiguredAIProvider

    class FailingSSLPrimaryCollection:
        async def update_one(self, *args, **kwargs):
            raise AutoReconnect("SSL handshake failed: ac-gxqurjg-shard-00-02.sh750bp.mongodb.net:27017: [SSL: TLSV1_ALERT_INTERNAL_ERROR]")

        async def insert_one(self, *args, **kwargs):
            raise AutoReconnect("SSL handshake failed: [SSL: TLSV1_ALERT_INTERNAL_ERROR]")

        async def find_one(self, *args, **kwargs):
            raise AutoReconnect("SSL handshake failed: [SSL: TLSV1_ALERT_INTERNAL_ERROR]")

    mgr = MongoDBManager()
    mgr.is_connected = True
    mgr._use_fallback = False
    mgr.db = {
        "generations": FailingSSLPrimaryCollection(),
        "projects": FailingSSLPrimaryCollection(),
        "project_versions": FailingSSLPrimaryCollection(),
    }

    monkeypatch.setattr("app.services.ai_builder_service.db_manager", mgr)
    monkeypatch.setattr("app.services.ai_builder_service.get_ai_provider", lambda *a, **kw: UnconfiguredAIProvider())

    async def _run():
        doc = await ai_builder_service.create_generation_record(
            prompt="Build a Student Management System",
            framework="react",
            user_id="user-tls-test",
        )
        # First write triggered SSL drop -> mgr cleanly switched to fallback and stored doc in memory
        assert mgr._use_fallback is True
        assert isinstance(mgr.generations, InMemoryAsyncCollection)

        # Simulate mid-stream primary collection failing again on status updates
        mgr.is_connected = True
        mgr._use_fallback = False

        events = []
        async for evt in ai_builder_service.stream_generation_events(
            generation_id=doc["generation_id"],
            prompt="Build a Student Management System",
            framework="react",
            user_id="user-tls-test",
        ):
            events.append(evt)

        assert events[-1]["stage"] == "complete"
        assert events[-1]["progress"] == 100
        assert "files" in events[-1]["data"]
        saved_gen = await mgr.generations.find_one({"generation_id": doc["generation_id"]})
        assert saved_gen is not None
        assert saved_gen["status"] == "complete"

    asyncio.run(_run())


def test_sandbox_preview_url_uses_isolated_origin_and_proxy_rewrites_html(monkeypatch):
    from app.services.sandbox_runner import sandbox_runner

    rt = sandbox_runner._get_or_create_runtime("ws-preview-iso")
    rt.frontend_port = 54321
    rt.status = "running"

    status_info = sandbox_runner.get_status("ws-preview-iso")
    assert status_info["preview_url"] == "http://127.0.0.1:54321/"
    assert status_info["proxy_url"] == "/api/workspaces/ws-preview-iso/preview/"

    class FakeResp:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        text = '<html><head><title>App</title></head><body><script type="module" src="/src/main.jsx"></script></body></html>'
        content = text.encode("utf-8")

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            assert url == "http://127.0.0.1:54321/"
            return FakeResp()

    monkeypatch.setattr("app.api.workspaces.httpx.AsyncClient", FakeAsyncClient)
    proxy_res = client.get("/api/workspaces/ws-preview-iso/preview/")
    assert proxy_res.status_code == 200
    assert '/api/workspaces/ws-preview-iso/preview/src/main.jsx' in proxy_res.text
    assert '<base href="/api/workspaces/ws-preview-iso/preview/" />' in proxy_res.text

    # Cleanup test runtime state
    sandbox_runner._runtimes.pop("ws-preview-iso", None)


def test_generated_ui_theme_sanitizer_and_page_error_boundary():
    from app.services.agent_orchestrator import sanitize_llm_page_theme
    from app.services.architecture_planner import build_deterministic_architecture_plan
    from app.services.code_generator import synthesize_project_from_spec
    from app.services.prompt_analyzer import _build_generic_fallback_specification

    dark_spec = _build_generic_fallback_specification("Build a Student Management System")
    dark_spec["ui_preferences"] = {"theme_mode": "dark", "layout_style": "sidebar_workspace"}
    plan = build_deterministic_architecture_plan(dark_spec)
    files = synthesize_project_from_spec(dark_spec, plan)

    # Generated App.jsx includes PageErrorBoundary so a single broken view never blanks the whole app
    assert "class PageErrorBoundary extends Component" in files["src/App.jsx"]
    assert "<PageErrorBoundary" in files["src/App.jsx"]

    # Generated index.css styles native inputs/selects cleanly for dark mode
    assert "input, select, textarea" in files["src/index.css"]
    assert "color-scheme: dark;" in files["src/index.css"]

    # Light-mode utility classes emitted by LLM in dark mode are rewritten cleanly using the spec's palette
    pal = dark_spec["color_palette"]
    raw_llm_jsx = '<div className="bg-white border-gray-200 text-gray-900"><thead className="bg-gray-50"><button className="bg-gray-200 hover:bg-gray-100">Tab</button></thead></div>'
    sanitized_dark = sanitize_llm_page_theme(raw_llm_jsx, dark_spec)
    assert "bg-white" not in sanitized_dark
    assert "bg-gray-50" not in sanitized_dark
    assert "bg-gray-200" not in sanitized_dark
    assert f"bg-[{pal['card']}]" in sanitized_dark
    assert f"border-[{pal['border']}]" in sanitized_dark
    assert f"text-[{pal['text']}]" in sanitized_dark

    # Domain prompts get varied palettes instead of always defaulting to #3867FF blue
    food_spec = _build_generic_fallback_specification("Build a food shop inventory system for Avon Namkeen")
    health_spec = _build_generic_fallback_specification("Build a Hospital Management System")
    career_spec = _build_generic_fallback_specification("Build a Careers Portal for Tech Innovations")
    assert food_spec["color_palette"]["primary"] != "#3867FF"
    assert health_spec["color_palette"]["primary"] != "#3867FF"
    assert career_spec["color_palette"]["primary"] != "#3867FF"
    assert len({food_spec["color_palette"]["primary"], health_spec["color_palette"]["primary"], career_spec["color_palette"]["primary"]}) == 3

    # Light mode specs keep light classes untouched
    light_spec = {**dark_spec, "ui_preferences": {"theme_mode": "light"}}
    assert sanitize_llm_page_theme(raw_llm_jsx, light_spec) == raw_llm_jsx


def test_rbac_enforcement_across_spec_frontend_and_both_backends():
    from app.services.architecture_planner import build_deterministic_architecture_plan
    from app.services.code_generator import synthesize_project_from_spec
    from app.services.prompt_analyzer import _normalize_llm_spec_payload

    raw_llm = {
        "brand_name": "CampusCore",
        "application_category": "Student Portal",
        "backend_stack": "node-express",
        "database_type": "mongodb",
        "roles": ["Admin", "Teacher", "Student", "Viewer"],
        "pages": [
            {"name": "Overview", "route": "/overview"},
            {"name": "Courses", "route": "/courses"},
            {"name": "Admin Settings", "route": "/admin-settings"},
        ],
        "entities": [
            {
                "name": "Course",
                "fields": [{"name": "title", "type": "text", "required": True}],
                "sample_records": [{"id": "c-1", "title": "Algorithms"}],
            }
        ],
    }
    spec = _normalize_llm_spec_payload(raw_llm, "Build a Student Portal with Admin, Teacher, Student and Viewer roles")
    role_map = {r["name"]: r["permissions"] for r in spec["roles"]}
    assert "delete" in role_map["Admin"]
    assert "update" in role_map["Teacher"] and "delete" not in role_map["Teacher"]
    assert role_map["Student"] == ["read", "create"]
    assert role_map["Viewer"] == ["read"]

    admin_page = next(p for p in spec["pages"] if p["name"] == "Admin Settings")
    assert "Student" not in admin_page["roles_allowed"]
    assert "Admin" in admin_page["roles_allowed"]

    plan = build_deterministic_architecture_plan(spec)
    node_files = synthesize_project_from_spec(spec, plan)
    assert "new Proxy(records" in node_files["src/hooks/useAppStore.js"]
    assert "hasPermission" in node_files["src/hooks/useAppStore.js"]
    assert "canAccessPage" in node_files["src/hooks/useAppStore.js"]
    assert "Role Access Restricted" in node_files["src/App.jsx"]
    assert "ROLE_PERMISSIONS" in node_files["backend/src/middleware/auth.js"]
    assert "requirePermission" in node_files["backend/src/routes/api.js"]
    assert "guard('delete')" in node_files["backend/src/routes/api.js"]

    # Also verify FastAPI backend RBAC wiring
    fastapi_spec = {**spec, "backend_stack": "fastapi"}
    fastapi_plan = build_deterministic_architecture_plan(fastapi_spec)
    fastapi_files = synthesize_project_from_spec(fastapi_spec, fastapi_plan)
    assert "ROLE_PERMISSIONS" in fastapi_files["backend/auth.py"]
    assert "require_permission" in fastapi_files["backend/auth.py"]
    assert "require_permission('delete')" in fastapi_files["backend/routes.py"]


@pytest.mark.skipif(
    os.getenv("FORMA_RUN_LIVE_OLLAMA_E2E") != "1",
    reason="Live Ollama qwen3:8b end-to-end test skipped unless FORMA_RUN_LIVE_OLLAMA_E2E=1",
)
def test_live_ollama_qwen3_health_and_generation():
    provider = LocalOllamaProvider(model_name="qwen3:8b", base_url="http://localhost:11434/v1")

    async def _run():
        health = await provider.verify_health(verify_inference=True)
        assert health["ready"] is True, health
        assert health["inference_verified"] is True

        spec = await analyze_prompt_requirements_async(
            "Build a complete Student Management System using React, Tailwind CSS, Node.js, Express.js and MongoDB.",
            provider=provider,
        )
        assert spec["analysis_source"] == "llm:local_llm"
        assert spec["backend_stack"] == "node-express"

    asyncio.run(_run())
