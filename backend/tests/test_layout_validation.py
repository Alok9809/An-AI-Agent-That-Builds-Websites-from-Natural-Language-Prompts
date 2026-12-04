import asyncio
import json
import sys
from pathlib import Path
from typing import Optional

import pytest
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.schemas.generation import (  # noqa: E402
    ProjectSpecification,
    SpecificationValidationError,
    UIPreferencesSpec,
    VALID_LAYOUT_STYLES,
)
from app.services.agent_orchestrator import AgentOrchestrator  # noqa: E402
from app.services.ai_provider import BaseAIProvider  # noqa: E402
from app.services.code_generator import _build_app_jsx, synthesize_project_from_spec  # noqa: E402
from app.services.code_validator import validate_project_files  # noqa: E402
from app.services.prompt_analyzer import (  # noqa: E402
    REQUIREMENT_ANALYZER_SYSTEM_PROMPT,
    _normalize_llm_spec_payload,
    analyze_prompt_requirements_async,
    normalize_density,
    normalize_layout_style,
    normalize_theme_mode,
)


def _base_spec_payload(layout_style: str = "sidebar_workspace") -> dict:
    return {
        "project_name": "IronPulse",
        "brand_name": "IronPulse",
        "slug": "ironpulse",
        "tagline": "Fitness Club OS",
        "description": "Gym management application",
        "application_category": "Fitness Management",
        "ui_preferences": {
            "layout_style": layout_style,
            "theme_mode": "dark",
            "density": "balanced",
        },
    }


def test_planner_prompt_constrains_layout_style_enum():
    for valid_layout in VALID_LAYOUT_STYLES:
        assert valid_layout in REQUIREMENT_ANALYZER_SYSTEM_PROMPT
    assert "modern" in REQUIREMENT_ANALYZER_SYSTEM_PROMPT
    assert "NEVER output" in REQUIREMENT_ANALYZER_SYSTEM_PROMPT


@pytest.mark.parametrize("layout_style", VALID_LAYOUT_STYLES)
def test_project_specification_accepts_all_valid_layouts(layout_style: str):
    spec = ProjectSpecification.model_validate(_base_spec_payload(layout_style))
    assert spec.ui_preferences.layout_style == layout_style


@pytest.mark.parametrize("bad_layout", ["modern", "minimal", "dashboard", "ecommerce", "alien_grid"])
def test_project_specification_rejects_unnormalized_invalid_layouts(bad_layout: str):
    with pytest.raises(ValidationError) as exc_info:
        ProjectSpecification.model_validate(_base_spec_payload(bad_layout))
    assert "layout_style" in str(exc_info.value)

    with pytest.raises(ValidationError):
        UIPreferencesSpec(layout_style=bad_layout)


@pytest.mark.parametrize(
    "raw_style,prompt,expected",
    [
        ("sidebar_workspace", "", "sidebar_workspace"),
        ("TOPBAR_STOREFRONT", "", "topbar_storefront"),
        ("Editorial Showcase", "", "editorial_showcase"),
        ("modern", "Build a Gym Management System with dashboard", "sidebar_workspace"),
        ("modern", "Build an online ecommerce shoe shop storefront", "topbar_storefront"),
        ("minimal", "Build a developer personal portfolio website", "editorial_showcase"),
        ("minimalist", "Build an internal CRM workspace", "sidebar_workspace"),
        ("dashboard", "", "sidebar_workspace"),
        ("Admin Panel", "", "sidebar_workspace"),
        ("ecommerce", "", "topbar_storefront"),
        ("e-commerce storefront", "", "topbar_storefront"),
        ("portal", "", "hybrid_portal"),
        ("Social Community", "", "hybrid_portal"),
        ("portfolio", "", "editorial_showcase"),
        ("landing page", "", "editorial_showcase"),
    ],
)
def test_layout_style_normalization_mappings(raw_style: str, prompt: str, expected: str):
    assert normalize_layout_style(raw_style, prompt=prompt) == expected
    assert normalize_layout_style(raw_style, prompt=prompt, raise_on_unknown=True) == expected


def test_unknown_layout_raises_when_strict_and_theme_density_normalize():
    with pytest.raises(ValueError) as exc_info:
        normalize_layout_style("alien_pyramid_999", raise_on_unknown=True)
    assert "Unsupported ui_preferences.layout_style" in str(exc_info.value)

    assert normalize_theme_mode("Dark Mode") == "dark"
    assert normalize_theme_mode("Light minimalist") == "light"
    assert normalize_density("dense") == "compact"
    assert normalize_density("comfortable") == "spacious"


class _ScriptedLLMProvider(BaseAIProvider):
    provider_name = "mock_local_llm"
    model_name = "qwen2.5-coder:7b"
    is_llm = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts_seen = []

    async def generate(self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4, json_mode: bool = False) -> str:
        self.prompts_seen.append(prompt)
        idx = min(len(self.prompts_seen) - 1, len(self.responses) - 1)
        payload = self.responses[idx]
        return json.dumps(payload) if isinstance(payload, dict) else str(payload)

    async def stream_generate(self, prompt: str, system_prompt=None, temperature: float = 0.4):
        yield "ok"


def test_llm_modern_layout_style_repaired_and_validated():
    provider = _ScriptedLLMProvider([
        {
            "project_name": "PulseGym Pro",
            "brand_name": "PulseGym",
            "application_category": "Gym Management System",
            "ui_preferences": {
                "layout_style": "modern",
                "theme_mode": "Dark Mode",
                "density": "comfortable",
            },
            "roles": ["Admin", "Trainer", "Member"],
            "pages": ["Dashboard", "Members", "Billing"],
            "entities": [{"name": "Member", "fields": ["name", "email", "plan"]}],
        }
    ])

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Gym Management System with RBAC",
            provider=provider,
        )
    )
    assert spec["analysis_source"] == "llm:mock_local_llm"
    assert spec["missing_llm_warning"] is None
    assert spec["ui_preferences"]["layout_style"] == "sidebar_workspace"
    assert spec["ui_preferences"]["theme_mode"] == "dark"
    assert spec["ui_preferences"]["density"] == "spacious"
    assert len(provider.prompts_seen) == 1


def test_retry_on_unmappable_layout_succeeds_without_fallback():
    provider = _ScriptedLLMProvider([
        {
            "project_name": "PulseGym",
            "brand_name": "PulseGym",
            "application_category": "Gym Management",
            "ui_preferences": {"layout_style": "alien_pyramid_999", "theme_mode": "dark"},
            "roles": ["Admin"],
            "pages": ["Dashboard"],
        },
        {
            "project_name": "PulseGym",
            "brand_name": "PulseGym",
            "application_category": "Gym Management",
            "ui_preferences": {"layout_style": "sidebar_workspace", "theme_mode": "dark"},
            "roles": ["Admin", "Trainer"],
            "pages": ["Dashboard", "Members"],
            "entities": [{"name": "Member", "fields": ["name"]}],
        },
    ])

    spec = asyncio.run(
        analyze_prompt_requirements_async(
            "Build a Gym Management System",
            provider=provider,
        )
    )
    assert len(provider.prompts_seen) == 2
    assert "PREVIOUS OUTPUT FAILED VALIDATION" in provider.prompts_seen[1]
    assert "alien_pyramid_999" in provider.prompts_seen[1]
    assert spec["analysis_source"] == "llm:mock_local_llm"
    assert spec["ui_preferences"]["layout_style"] == "sidebar_workspace"


def test_persistent_invalid_llm_spec_raises_and_orchestrator_never_silently_falls_back():
    always_invalid = _ScriptedLLMProvider([
        {
            "project_name": "BrokenApp",
            "brand_name": "BrokenApp",
            "application_category": "Broken",
            "ui_preferences": {"layout_style": "alien_pyramid_999", "theme_mode": "dark"},
        }
    ])

    with pytest.raises(SpecificationValidationError) as exc_info:
        asyncio.run(
            analyze_prompt_requirements_async(
                "Build a Gym Management System",
                provider=always_invalid,
            )
        )
    err = exc_info.value
    assert err.provider == "mock_local_llm"
    assert err.attempts >= 2
    assert len(err.validation_errors) >= 1

    async def _collect_events():
        orch = AgentOrchestrator(provider=always_invalid)
        events = []
        async for evt in orch.execute_pipeline("proj-test-fail", "Build a Gym Management System"):
            events.append(evt)
        return events

    events = asyncio.run(_collect_events())
    assert any(e.get("stage") == "error" and e.get("agent") == "planner" for e in events)
    assert not any(e.get("stage") == "_orchestrator_result" for e in events)
    err_evt = next(e for e in events if e.get("stage") == "error")
    assert err_evt["data"]["error_type"] == "SpecificationValidationError"
    assert err_evt["data"]["tasks"][0]["status"] == "failed"


def test_duplicate_page_imports_deduplicated_and_caught_by_validator():
    raw_with_dup_pages = {
        "project_name": "EcoMart",
        "brand_name": "EcoMart",
        "application_category": "E-Commerce",
        "ui_preferences": {"layout_style": "topbar_storefront", "theme_mode": "dark"},
        "roles": ["Admin", "Seller", "Customer"],
        "pages": [
            {"name": "Product Management", "route": "/products", "roles_allowed": ["Admin"]},
            {"name": "Order Management", "route": "/orders", "roles_allowed": ["All"]},
            {"name": "Product Management", "route": "/seller-products", "roles_allowed": ["Seller"]},
        ],
        "entities": [{"name": "Product", "fields": ["title", "price"]}],
    }

    normalized = _normalize_llm_spec_payload(raw_with_dup_pages, "Build EcoMart ecommerce")
    product_pages = [p for p in normalized["pages"] if p["name"] == "Product Management"]
    assert len(product_pages) == 1
    assert set(product_pages[0]["roles_allowed"]) == {"Admin", "Seller"}

    # Even if raw spec bypasses normalization, _build_app_jsx must never emit duplicate import declarations
    app_jsx = _build_app_jsx(raw_with_dup_pages)
    assert app_jsx.count("import ProductManagementPage from './pages/ProductManagementPage.jsx';") == 1
    assert "/products" in app_jsx and "/seller-products" in app_jsx

    # Full synthesis produces clean valid files with zero duplicate declarations
    files = synthesize_project_from_spec(normalized)
    check = validate_project_files(files)
    assert check["valid"] is True, check["errors"]

    # Validator explicitly rejects duplicate imported identifiers if injected into any JSX file
    broken = dict(files)
    broken["src/App.jsx"] = app_jsx.replace(
        "import OrderManagementPage from './pages/OrderManagementPage.jsx';",
        "import OrderManagementPage from './pages/OrderManagementPage.jsx';\nimport ProductManagementPage from './pages/ProductManagementPage.jsx';",
    )
    bad_check = validate_project_files(broken)
    assert bad_check["valid"] is False
    assert any("already been declared" in e["error"] for e in bad_check["errors"])
