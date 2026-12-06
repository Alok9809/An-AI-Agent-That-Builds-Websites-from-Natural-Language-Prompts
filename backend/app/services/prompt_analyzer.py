import asyncio
import html as html_lib
import json
import logging
import re
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.core.config import settings
from app.schemas.generation import (
    APIEndpointSpec,
    AuthRequirementsSpec,
    ColorPaletteSpec,
    DatabaseCollectionSpec,
    EntityFieldSpec,
    EntitySpec,
    ModuleSpec,
    NavigationItemSpec,
    NavigationStructureSpec,
    PageSpec,
    ProjectSpecification,
    ResponsiveDesignSpec,
    RoleSpec,
    SpecificationValidationError,
    TypographySpec,
    UIPreferencesSpec,
    VALID_DENSITIES,
    VALID_LAYOUT_STYLES,
    VALID_THEME_MODES,
)
from app.services.ai_provider import BaseAIProvider, get_ai_provider, strip_code_fences

logger = logging.getLogger("forma.prompt_analyzer")

REQUIREMENT_ANALYZER_SYSTEM_PROMPT = """Return ONE minified single-line JSON object (no whitespace/newlines) for ProjectSpecification schema:
{"brand_name":"...","application_category":"...","backend_stack":"node-express","database_type":"mongodb","ui_preferences":{"layout_style":"sidebar_workspace","theme_mode":"dark","density":"balanced"},"color_palette":{"primary":"#...","secondary":"#...","accent":"#...","background":"#...","surface":"#...","card":"#...","text":"#...","border":"#..."},"roles":[{"name":"Admin","permissions":["create","read","update","delete","export","manage_roles"],"default_route":"/dashboard"}],"pages":[{"name":"...","route":"/...", "purpose":"3-6 words","entities_used":["Record"]}],"entities":[{"name":"Record","fields":["title","email","status"]}],"auth_requirements":{"enabled":true,"roles":["Admin"]}}
Rules:
- layout_style MUST be "sidebar_workspace", "topbar_storefront", "hybrid_portal", or "editorial_showcase" (NEVER output "modern", "minimal", "clean", "dashboard", or "ecommerce").
- Consolidate ALL modules into AT MOST 4 cohesive workspace pages (e.g. "Dashboard", "Students & Courses", "Attendance & Timetable", "Fees & Exams") and 3-4 core entities with 3-5 field names each as string arrays.
- Omit project_name, slug, tagline, description, sample_records, api_requirements, and database_requirements (all auto-derived).
- NEVER use Bootstrap hexes (#0056b3,#007bff,#343a40,#495057,#555960,#6c757d,#3867ff). Return ONLY single-line JSON."""

HTML_MODIFY_SYSTEM_PROMPT = """You are a Senior Frontend Engineer modifying an existing standalone HTML5 + Tailwind CSS + Vanilla JS application.
Understand the existing HTML structure, preserve all working navigation, styles, and scripts, and apply ONLY the user's requested modification.
Do NOT replace the page with placeholder content.
Return ONLY the complete updated HTML document starting with <!DOCTYPE html>, with no markdown fences."""


def _detect_requested_stack(prompt: str) -> Dict[str, Any]:
    """Detects explicitly requested frontend, backend, database, and integrations from prompt."""
    p = (prompt or "").lower()

    frontend_stack = "react-vite"
    if any(k in p for k in ["vanilla html", "static html", "only html", "html, css and js", "html css js", "pure html"]):
        frontend_stack = "html-js"

    has_node_express = any(k in p for k in ["node.js", "nodejs", "express.js", "expressjs", "express ", "mern"])
    has_fastapi = any(k in p for k in ["fastapi", "python backend", "django", "flask"])
    is_simple_frontend_site = (
        any(k in p for k in ["portfolio", "landing page", "brochure", "personal website", "agency website", "showcase website", "frontend only", "frontend-only"])
        and not any(k in p for k in ["backend", "api", "database", "mongodb", "postgres", "postgresql", "mysql", "sqlite", "express", "fastapi", "node.js", "crud", "management system", "erp", "crm", "saas", "e-commerce", "ecommerce", "inventory", "hospital", "school", "student", "authentication", "login"])
    )

    if has_node_express:
        backend_stack = "node-express"
        needs_backend = True
    elif has_fastapi:
        backend_stack = "fastapi"
        needs_backend = True
    elif is_simple_frontend_site:
        backend_stack = "none"
        needs_backend = False
    else:
        backend_stack = "fastapi"
        needs_backend = True

    if not needs_backend:
        database_type = "none"
    elif any(k in p for k in ["postgresql", "postgres"]):
        database_type = "postgresql"
    elif "mysql" in p:
        database_type = "mysql"
    elif "sqlite" in p:
        database_type = "sqlite"
    else:
        database_type = "mongodb"

    integrations: List[str] = []
    for key, label in [
        ("stripe", "Stripe Payments"),
        ("razorpay", "Razorpay Payments"),
        ("payment", "Payment Gateway"),
        ("email", "Email Notifications"),
        ("oauth", "OAuth2 SSO"),
        ("analytics", "Analytics Telemetry"),
        ("websocket", "WebSockets"),
        ("csv", "CSV Export"),
    ]:
        if key in p and label not in integrations:
            integrations.append(label)

    frontend_label = "HTML5 + CSS3 + Vanilla JS" if frontend_stack == "html-js" else "React 19 + Vite + Tailwind CSS"
    backend_label = (
        "Node.js + Express.js"
        if backend_stack == "node-express"
        else ("FastAPI (Python 3.12)" if backend_stack == "fastapi" else "None (Client-side only)")
    )

    return {
        "frontend_stack": frontend_stack,
        "backend_stack": backend_stack,
        "database_type": database_type,
        "frontend_framework": frontend_label,
        "backend_framework": backend_label,
        "needs_backend_scaffolding": needs_backend,
        "integrations": integrations,
    }


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (value or "forma-app").strip().lower()).strip("-")
    return s or "forma-app"


def _singularize(word: str) -> str:
    w = re.sub(r"[^a-zA-Z0-9]", "", word or "")
    if not w:
        return "Record"
    lw = w.lower()
    if lw.endswith("ies") and len(w) > 4:
        return w[:-3].capitalize() + "y"
    if lw.endswith(("ses", "xes", "ches", "shes")) and len(w) > 4:
        return w[:-2].capitalize()
    if lw.endswith("s") and not lw.endswith("ss") and len(w) > 3:
        return w[:-1].capitalize()
    return w.capitalize()


def _pluralize(word: str) -> str:
    w = re.sub(r"[^a-zA-Z0-9\s]", "", word or "").strip()
    if not w:
        return "Records"
    if w.lower().endswith(("tracking", "billing", "messaging", "analytics", "management")):
        return w.title()
    if w.lower().endswith("s"):
        return w.title()
    if w.lower().endswith("y") and len(w) > 2 and w[-2].lower() not in "aeiou":
        return (w[:-1] + "ies").title()
    return (w + "s").title()


def _extract_brand_name(prompt: str, fallback_title: str) -> str:
    explicit = re.search(
        r'(?:called|named|brand)\s+["\'\*`]*([A-Za-z0-9][A-Za-z0-9\s_-]{1,30}?)["\'\*`]*(?=\s*(?:,|\.|-|$)|\s+(?:with|for|an|a|that|to|in|on)\b)',
        prompt,
        re.IGNORECASE,
    )
    if explicit:
        candidate = explicit.group(1).strip(" .,-*")
        if len(candidate) >= 2:
            return candidate

    bold_match = re.search(r"\*\*([A-Za-z0-9][A-Za-z0-9\s_-]{1,28})\*\*", prompt)
    if bold_match:
        return bold_match.group(1).strip()

    stop = {
        "build", "create", "make", "design", "develop", "generate", "modern", "complete",
        "full", "responsive", "premium", "website", "web", "app", "application", "platform",
        "system", "portal", "software", "dashboard", "store", "marketplace", "with", "for",
        "and", "the", "a", "an", "to", "using", "management", "ecommerce", "e-commerce",
        "student", "students", "university", "school", "college", "hospital", "clinic",
        "medical", "healthcare", "job", "jobs", "career", "recruitment", "saas", "crm",
        "inventory", "restaurant", "restaurants", "food", "delivery", "portfolio", "developer",
        "personal", "real", "estate", "social", "media", "online", "digital", "enterprise",
        "ai", "chatbot", "learning",
    }
    words = [w.strip(",.:;!?") for w in prompt.split()]
    proper = []
    for w in words[:6]:
        if not w:
            continue
        if w.lower() in stop:
            if proper:
                break
            continue
        if w[0].isupper() and len(w) > 1:
            proper.append(w)
        elif proper:
            break
    return " ".join(proper[:3]) if proper else fallback_title


CURATED_THEMES: Dict[str, Dict[str, str]] = {
    "emerald_obsidian": {
        "primary": "#10B981", "secondary": "#14B8A6", "accent": "#34D399",
        "background": "#070E0C", "surface": "#0D1714", "card": "#13221D",
        "text": "#F1F5F9", "muted": "#94A3B8", "border": "#1F352E",
    },
    "saffron_espresso": {
        "primary": "#F59E0B", "secondary": "#EA580C", "accent": "#FBBF24",
        "background": "#110D09", "surface": "#1A130D", "card": "#241B12",
        "text": "#FEF3C7", "muted": "#D6BFA8", "border": "#3A2B1D",
    },
    "violet_nebula": {
        "primary": "#8B5CF6", "secondary": "#EC4899", "accent": "#A78BFA",
        "background": "#0B0914", "surface": "#120E1F", "card": "#1A142D",
        "text": "#F5F3FF", "muted": "#A79EC2", "border": "#2E244D",
    },
    "teal_clinical": {
        "primary": "#14B8A6", "secondary": "#06B6D4", "accent": "#38BDF8",
        "background": "#071114", "surface": "#0C1A1E", "card": "#11252B",
        "text": "#ECFEFF", "muted": "#8CB3BE", "border": "#1B3942",
    },
    "crimson_noir": {
        "primary": "#F43F5E", "secondary": "#FB7185", "accent": "#F59E0B",
        "background": "#11090C", "surface": "#190E12", "card": "#24141A",
        "text": "#FFF1F2", "muted": "#C49AA3", "border": "#3B1E28",
    },
    "gold_graphite": {
        "primary": "#EAB308", "secondary": "#F97316", "accent": "#FDE047",
        "background": "#0B0B0E", "surface": "#131317", "card": "#1C1C22",
        "text": "#FAFAFA", "muted": "#A1A1AA", "border": "#2B2B34",
    },
    "ivory_editorial": {
        "primary": "#0F766E", "secondary": "#0284C7", "accent": "#E11D48",
        "background": "#F8FAFC", "surface": "#FFFFFF", "card": "#FFFFFF",
        "text": "#0F172A", "muted": "#475569", "border": "#E2E8F0",
    },
    "cobalt_midnight": {
        "primary": "#3867FF", "secondary": "#06B6D4", "accent": "#F052C7",
        "background": "#080B14", "surface": "#0C101D", "card": "#111A30",
        "text": "#F5F5F7", "muted": "#8F9CAE", "border": "#252B3A",
    },
}


def _extract_color_preferences(prompt: str) -> ColorPaletteSpec:
    p = (prompt or "").lower()
    if "emerald" in p or "green" in p or "mint" in p or "forest" in p:
        palette = dict(CURATED_THEMES["emerald_obsidian"])
    elif "purple" in p or "violet" in p or "lavender" in p or "neon" in p:
        palette = dict(CURATED_THEMES["violet_nebula"])
    elif "amber" in p or "gold" in p or "orange" in p or "saffron" in p:
        palette = dict(CURATED_THEMES["gold_graphite"])
    elif "rose" in p or "red" in p or "crimson" in p or "ruby" in p:
        palette = dict(CURATED_THEMES["crimson_noir"])
    elif "cyan" in p or "teal" in p:
        palette = dict(CURATED_THEMES["teal_clinical"])
    elif "blue" in p or "cobalt" in p or "navy" in p or "sapphire" in p:
        palette = dict(CURATED_THEMES["cobalt_midnight"])
    elif "monochrome" in p or "black-and-white" in p or "minimal black" in p:
        palette = {
            "primary": "#FFFFFF", "secondary": "#94A3B8", "accent": "#E2E8F0",
            "background": "#050505", "surface": "#0C0C0C", "card": "#141414",
            "text": "#FFFFFF", "muted": "#A1A1AA", "border": "#27272A",
        }
    elif any(k in p for k in ("food", "restaurant", "bakery", "cafe", "namkeen", "snack", "ecommerce", "e-commerce", "shop", "store", "retail")):
        palette = dict(CURATED_THEMES["saffron_espresso"])
    elif any(k in p for k in ("hospital", "clinic", "health", "medical", "pharmacy", "dental", "fitness", "wellness")):
        palette = dict(CURATED_THEMES["teal_clinical"])
    elif any(k in p for k in ("career", "job", "design", "agency", "music", "video", "ai ", "creative", "gaming", "event")):
        palette = dict(CURATED_THEMES["violet_nebula"])
    elif any(k in p for k in ("architecture", "luxury", "real estate", "property", "portfolio", "hotel", "legal")):
        palette = dict(CURATED_THEMES["gold_graphite"])
    elif any(k in p for k in ("food delivery", "news", "blog", "magazine", "minimal")):
        palette = dict(CURATED_THEMES["crimson_noir"])
    else:
        non_blue_pool = ["emerald_obsidian", "violet_nebula", "teal_clinical", "saffron_espresso", "gold_graphite", "crimson_noir"]
        bucket = sum(p.encode("utf-8", errors="ignore")) % len(non_blue_pool)
        palette = dict(CURATED_THEMES[non_blue_pool[bucket]])

    if any(w in p for w in ["light theme", "light mode", "clean white", "white background"]):
        palette.update({
            "background": "#F8FAFC",
            "surface": "#FFFFFF",
            "card": "#FFFFFF",
            "text": "#0F172A",
            "muted": "#475569",
            "border": "#E2E8F0",
        })
    return ColorPaletteSpec(**palette)


def _derive_role_permissions(role_name: str, index: int = 0) -> List[str]:
    """Derives explicit RBAC permissions from a role name and hierarchy rank."""
    rn = (role_name or "").strip().lower()
    if any(k in rn for k in ("admin", "super", "owner", "director", "principal")):
        return ["create", "read", "update", "delete", "export", "manage_roles"]
    if any(k in rn for k in ("manager", "staff", "teacher", "doctor", "nurse", "hr", "recruiter", "moderator", "editor", "operator")):
        return ["create", "read", "update", "export"]
    if any(k in rn for k in ("viewer", "guest", "auditor", "readonly", "read-only", "observer")):
        return ["read"]
    if index == 0:
        return ["create", "read", "update", "delete", "export", "manage_roles"]
    return ["read", "create"]


def _extract_roles_from_prompt(prompt: str) -> List[RoleSpec]:
    """Generic linguistic role extractor (looks for explicit `<A>, <B> and <C> roles/accounts`)."""
    match = re.search(
        r"(?:with|for)\s+([A-Za-z0-9,\s&/-]+?)\s+(?:roles|accounts|users|personas)",
        prompt,
        re.IGNORECASE,
    )
    if match:
        raw_roles = [r.strip(" .") for r in re.split(r",|\band\b", match.group(1)) if r.strip()]
        cleaned = [r.title() for r in raw_roles if 2 <= len(r) <= 24]
        if cleaned:
            return [
                RoleSpec(
                    name=r,
                    description=f"{r} workspace access and actions",
                    permissions=_derive_role_permissions(r, idx),
                    default_route="/dashboard",
                )
                for idx, r in enumerate(cleaned[:5])
            ]
    return [
        RoleSpec(name="Admin", description="Full workspace administration", permissions=["create", "read", "update", "delete", "export", "manage_roles"], default_route="/dashboard"),
        RoleSpec(name="User", description="Standard interactive access", permissions=["read", "create"], default_route="/dashboard"),
    ]


def _extract_feature_phrases(prompt: str) -> List[str]:
    """Extracts noun/module phrases from the prompt's own clauses without hardcoded domain tables."""
    without_roles = re.sub(
        r"(?:with|for)\s+[A-Za-z0-9,\s&/-]+?\s+(?:roles|accounts|users|personas)",
        "",
        prompt,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[•\n;]+", ",", without_roles)
    # Grab clauses after "with", "including", or commas
    parts = [s.strip(" .:-") for s in re.split(r",|\band\b|\bwith\b|\bincluding\b", cleaned, flags=re.IGNORECASE)]
    ignore = {
        "a", "an", "the", "complete", "modern", "full", "responsive", "build", "create",
        "make", "design", "develop", "website", "web", "app", "application", "platform",
        "system", "portal", "software",
    }
    phrases: List[str] = []
    for part in parts:
        tokens = [t for t in part.split() if t.lower() not in ignore]
        phrase = " ".join(tokens).strip()
        if 2 <= len(phrase) <= 40 and phrase.lower() not in {p.lower() for p in phrases}:
            phrases.append(phrase)
    return phrases[:8]


def _infer_generic_fields(entity_name: str, plural_name: str) -> tuple[List[EntityFieldSpec], List[Dict[str, Any]]]:
    """Synthesizes clean schema fields purely from generic structural properties of any entity name."""
    lower = plural_name.lower()
    code_prefix = re.sub(r"[^A-Za-z]", "", entity_name)[:3].upper() or "REC"
    has_amount = any(k in lower for k in ["fee", "bill", "billing", "order", "payment", "price", "cart", "invoice", "salary", "budget", "menu"])
    has_date = any(k in lower for k in ["appointment", "attendance", "exam", "schedule", "delivery", "order", "booking", "event", "tracking"])

    fields = [
        EntityFieldSpec(name="referenceId", label="ID", type="text", example=f"{code_prefix}-101"),
        EntityFieldSpec(name="title", label=f"{entity_name} Name / Title", type="text", example=f"Primary {entity_name}"),
        EntityFieldSpec(name="details", label="Details", type="text", example=f"{entity_name} specification & notes"),
    ]
    if has_amount:
        fields.append(EntityFieldSpec(name="amount", label="Amount", type="currency", example=125))
    if has_date:
        fields.append(EntityFieldSpec(name="scheduledDate", label="Date", type="date", example="2026-12-01"))
    fields.append(EntityFieldSpec(name="owner", label="Owner / Contact", type="text", example="Workspace Member"))
    fields.append(EntityFieldSpec(name="status", label="Status", type="status", options=["Active", "Pending", "Completed"], example="Active"))

    samples = []
    statuses = ["Active", "Pending", "Completed"]
    for idx in range(1, 4):
        rec: Dict[str, Any] = {
            "id": f"{code_prefix.lower()}-{idx}",
            "referenceId": f"{code_prefix}-10{idx}",
            "title": f"{entity_name} Entry #{idx}",
            "details": f"Managed {plural_name.lower()} record ({statuses[idx - 1].lower()})",
            "owner": f"Member {idx}",
            "status": statuses[idx - 1],
        }
        if has_amount:
            rec["amount"] = 95 * idx
        if has_date:
            rec["scheduledDate"] = f"2026-12-0{idx}"
        samples.append(rec)

    return fields, samples


def _build_generic_fallback_specification(prompt: str) -> Dict[str, Any]:
    """
    Generic, transparent fallback specification builder used ONLY when no external LLM
    is configured or when all LLM retries fail.
    Contains ZERO hardcoded domain architecture branches.
    """
    p = prompt.lower()
    clauses = _extract_feature_phrases(prompt)

    # Derive category label from the opening subject of the prompt
    subject_match = re.search(
        r"^(?:build|create|make|design|develop)?\s*(?:a|an)?\s*(?:complete|modern|full|responsive)?\s*([A-Za-z0-9\s&-]{3,42}?)(?:\s+(?:with|for|including|,|$))",
        prompt.strip(),
        re.IGNORECASE,
    )
    app_category = subject_match.group(1).strip().title() if subject_match else "Custom Web Application"
    brand = _extract_brand_name(prompt, app_category.split()[0] + "Hub" if app_category else "FormaApp")

    roles = _extract_roles_from_prompt(prompt)
    palette = _extract_color_preferences(prompt)

    # Build generic entities from the feature phrases explicitly named in the user prompt
    candidate_phrases = [c for c in clauses if c.lower() not in app_category.lower()]
    if not candidate_phrases:
        candidate_phrases = [app_category.split()[0] or "Record", "Activity"]

    entities: List[EntitySpec] = []
    seen_ent = set()
    for phrase in candidate_phrases[:5]:
        head = phrase.split()[0]
        ent_name = _singularize(head)
        if ent_name.lower() in seen_ent or len(ent_name) < 2:
            continue
        seen_ent.add(ent_name.lower())
        plural_name = _pluralize(phrase)
        fields, samples = _infer_generic_fields(ent_name, plural_name)
        entities.append(
            EntitySpec(
                name=ent_name,
                plural_name=plural_name,
                description=f"Records for {phrase} (parsed generically from prompt)",
                fields=fields,
                sample_records=samples,
            )
        )

    if not entities:
        fields, samples = _infer_generic_fields("Item", "Items")
        entities.append(EntitySpec(name="Item", plural_name="Items", description="Primary workspace records", fields=fields, sample_records=samples))

    # Build pages: Overview + one module page per extracted entity
    pages: List[PageSpec] = [
        PageSpec(
            name="Overview",
            route="/dashboard",
            icon="LayoutDashboard",
            purpose=f"Live summary and KPIs for {app_category}",
            roles_allowed=[r.name for r in roles],
            entities_used=[e.name for e in entities],
            interactive_actions=["Inspect metrics", "Quick create"],
        )
    ]
    for ent in entities:
        route = "/" + _slugify(ent.plural_name)
        if not any(pg.route == route for pg in pages):
            pages.append(
                PageSpec(
                    name=ent.plural_name,
                    route=route,
                    icon="Layers",
                    purpose=f"Search, filter, create, edit, and manage {ent.plural_name.lower()}",
                    roles_allowed=[r.name for r in roles],
                    entities_used=[ent.name],
                    interactive_actions=["Create", "Edit", "Delete", "Filter"],
                )
            )

    stack_info = _detect_requested_stack(prompt)
    include_backend = stack_info["needs_backend_scaffolding"]
    layout_style = (
        "editorial_showcase"
        if not include_backend
        else (
            "topbar_storefront"
            if any(k in p for k in ["store", "shop", "marketplace", "delivery", "food"])
            else "hybrid_portal"
            if any(k in p for k in ["portal", "social", "community"])
            else "sidebar_workspace"
        )
    )

    nav_items = [NavigationItemSpec(label=pg.name, route=pg.route, icon=pg.icon) for pg in pages]
    modules = [
        ModuleSpec(name=pg.name, description=pg.purpose, page_route=pg.route, capabilities=pg.interactive_actions or ["Create", "Read", "Update", "Delete"])
        for pg in pages
    ]
    db_collections = (
        [
            DatabaseCollectionSpec(name=_slugify(e.plural_name).replace("-", "_"), fields=[f.name for f in e.fields])
            for e in entities
        ]
        if include_backend
        else []
    )
    api_endpoints: List[APIEndpointSpec] = []
    if include_backend:
        for e in entities:
            ep = _slugify(e.plural_name)
            api_endpoints.extend([
                APIEndpointSpec(method="GET", path=f"/api/{ep}", description=f"List {e.plural_name.lower()}", auth_required=True, roles=[r.name for r in roles]),
                APIEndpointSpec(method="POST", path=f"/api/{ep}", description=f"Create {e.plural_name.lower()}", auth_required=True, roles=[roles[0].name]),
                APIEndpointSpec(method="PUT", path=f"/api/{ep}/{{id}}", description=f"Update {e.plural_name.lower()}", auth_required=True, roles=[roles[0].name]),
                APIEndpointSpec(method="DELETE", path=f"/api/{ep}/{{id}}", description=f"Delete {e.plural_name.lower()}", auth_required=True, roles=[roles[0].name]),
            ])

    return ProjectSpecification(
        project_name=brand,
        brand_name=brand,
        slug=_slugify(brand),
        tagline=f"{app_category} workspace",
        description=prompt.strip(),
        project_objective=prompt.strip()[:240],
        application_category=app_category,
        target_users=[r.name for r in roles],
        roles=roles,
        pages=pages,
        features_and_modules=modules,
        entities=entities,
        ui_preferences=UIPreferencesSpec(
            layout_style=layout_style,
            theme_mode="light" if palette.background.upper() in {"#F8FAFC", "#FFFFFF"} else "dark",
        ),
        color_palette=palette,
        typography=TypographySpec(),
        navigation_structure=NavigationStructureSpec(
            type="topbar" if layout_style in {"topbar_storefront", "editorial_showcase"} else "sidebar",
            items=nav_items,
        ),
        frontend_stack=stack_info["frontend_stack"],
        backend_stack=stack_info["backend_stack"],
        database_type=stack_info["database_type"],
        frontend_framework=stack_info["frontend_framework"],
        backend_framework=stack_info["backend_framework"],
        integrations=stack_info["integrations"],
        business_logic_rules=[f"Validate and manage {e.plural_name} records" for e in entities],
        functional_requirements=[pg.purpose for pg in pages if pg.purpose],
        database_requirements=db_collections,
        api_requirements=api_endpoints,
        auth_requirements=AuthRequirementsSpec(
            enabled=include_backend,
            roles=[r.name for r in roles],
            flows=["login", "register", "role_switch"] if include_backend else [],
        ),
        responsive_design=ResponsiveDesignSpec(),
        domain_workflows=[f"Manage {e.plural_name}" for e in entities],
        needs_backend_scaffolding=include_backend,
        analysis_source="generic_nlp_fallback",
        missing_llm_warning=(
            "Running generic prompt-parsing fallback because no live AI provider was available. "
            "Configure local Ollama (`AI_PROVIDER=local_llm`) or an API key in backend/.env."
        ),
    ).model_dump()


def _reconcile_requested_stack(spec_dict: Dict[str, Any], prompt: str) -> Dict[str, Any]:
    """Ensures explicit user stack requests (e.g. Node.js/Express/MongoDB or frontend-only) are respected."""
    detected = _detect_requested_stack(prompt)
    p = (prompt or "").lower()

    if any(k in p for k in ["node.js", "nodejs", "express.js", "expressjs", "express ", "mern"]):
        spec_dict["backend_stack"] = "node-express"
        spec_dict["backend_framework"] = "Node.js + Express.js"
        spec_dict["needs_backend_scaffolding"] = True
    elif any(k in p for k in ["fastapi", "python backend"]):
        spec_dict["backend_stack"] = "fastapi"
        spec_dict["backend_framework"] = "FastAPI (Python 3.12)"
        spec_dict["needs_backend_scaffolding"] = True
    elif detected["needs_backend_scaffolding"] and spec_dict.get("backend_stack") in {"node-express", "fastapi"}:
        spec_dict["needs_backend_scaffolding"] = True
        if not spec_dict.get("backend_framework"):
            spec_dict["backend_framework"] = (
                "Node.js + Express.js" if spec_dict["backend_stack"] == "node-express" else "FastAPI (Python 3.12)"
            )
    elif not detected["needs_backend_scaffolding"] and (
        spec_dict.get("backend_stack") == "none" or not spec_dict.get("needs_backend_scaffolding", True)
    ):
        spec_dict["backend_stack"] = "none"
        spec_dict["database_type"] = "none"
        spec_dict["needs_backend_scaffolding"] = False
        spec_dict["backend_framework"] = "None (Client-side only)"
    elif not detected["needs_backend_scaffolding"] and not spec_dict.get("api_requirements"):
        spec_dict["backend_stack"] = "none"
        spec_dict["backend_framework"] = "None (Client-side only)"
        spec_dict["database_type"] = "none"
        spec_dict["needs_backend_scaffolding"] = False

    if any(k in p for k in ["postgresql", "postgres"]):
        spec_dict["database_type"] = "postgresql"
    elif "mysql" in p:
        spec_dict["database_type"] = "mysql"
    elif "sqlite" in p:
        spec_dict["database_type"] = "sqlite"
    elif any(k in p for k in ["mongodb", "mongo", "mongoose"]):
        spec_dict["database_type"] = "mongodb"

    if detected["frontend_stack"] == "html-js":
        spec_dict["frontend_stack"] = "html-js"
        spec_dict["frontend_framework"] = "HTML5 + CSS3 + Vanilla JS"
    if detected["integrations"] and not spec_dict.get("integrations"):
        spec_dict["integrations"] = detected["integrations"]
    if not spec_dict.get("project_objective"):
        spec_dict["project_objective"] = prompt.strip()[:240]
    return spec_dict


def _normalize_llm_spec_payload(raw: Dict[str, Any], prompt: str) -> Dict[str, Any]:
    """Coerces compact/flexible local-LLM JSON output into strict ProjectSpecification structure."""
    data = dict(raw or {})
    if "data" in data and isinstance(data["data"], dict):
        data = data["data"]

    brand = str(data.get("brand_name") or data.get("project_name") or _extract_brand_name(prompt, "FORMA App")).strip()
    data["project_name"] = str(data.get("project_name") or brand)
    data["brand_name"] = brand
    data["slug"] = str(data.get("slug") or _slugify(brand))
    data["tagline"] = str(data.get("tagline") or f"{brand} workspace")
    data["description"] = str(data.get("description") or prompt.strip())
    data["project_objective"] = str(data.get("project_objective") or data["description"][:240])
    data["application_category"] = str(data.get("application_category") or "Web Application")

    # Ensure rich domain-tailored palette instead of repeating generic blue (#3867FF) or dated Bootstrap colors (#0056B3/#343A40)
    derived_palette = _extract_color_preferences(prompt).model_dump()
    raw_pal = data.get("color_palette")
    p_low = (prompt or "").lower()
    explicit_blue = any(tok in p_low for tok in ("blue", "cobalt", "navy", "sapphire"))
    generic_or_bootstrap_primary = {"#3867FF", "#0056B3", "#007BFF", "#2563EB", "#3B82F6", "#0D6EFD"}
    bootstrap_neutrals = {"#343A40", "#495057", "#555960", "#6C757D", "#212529", "#ADB5BD"}
    raw_primary = str(raw_pal.get("primary", "")).strip().upper() if isinstance(raw_pal, dict) else ""
    raw_bg = str(raw_pal.get("background", "")).strip().upper() if isinstance(raw_pal, dict) else ""
    if (
        not isinstance(raw_pal, dict)
        or not raw_primary
        or (raw_primary in generic_or_bootstrap_primary and not explicit_blue)
        or raw_bg in bootstrap_neutrals
    ):
        data["color_palette"] = derived_palette
    else:
        merged_pal = {**derived_palette, **{k: v for k, v in raw_pal.items() if isinstance(v, str) and v.strip()}}
        for slot in ("background", "surface", "card", "border", "text", "secondary", "accent"):
            if str(merged_pal.get(slot, "")).strip().upper() in bootstrap_neutrals | generic_or_bootstrap_primary and not explicit_blue:
                merged_pal[slot] = derived_palette[slot]
        data["color_palette"] = merged_pal

LAYOUT_STYLE_ALIASES: Dict[str, str] = {
    "sidebar_workspace": "sidebar_workspace",
    "topbar_storefront": "topbar_storefront",
    "hybrid_portal": "hybrid_portal",
    "editorial_showcase": "editorial_showcase",
    # Functional workspace / dashboard equivalents
    "dashboard": "sidebar_workspace",
    "admin": "sidebar_workspace",
    "admin_panel": "sidebar_workspace",
    "admin_dashboard": "sidebar_workspace",
    "workspace": "sidebar_workspace",
    "sidebar": "sidebar_workspace",
    "saas": "sidebar_workspace",
    "crm": "sidebar_workspace",
    "erp": "sidebar_workspace",
    "hrm": "sidebar_workspace",
    "hms": "sidebar_workspace",
    "management": "sidebar_workspace",
    "management_system": "sidebar_workspace",
    "analytics": "sidebar_workspace",
    "console": "sidebar_workspace",
    "internal_tool": "sidebar_workspace",
    "b2b": "sidebar_workspace",
    # Storefront / e-commerce equivalents
    "ecommerce": "topbar_storefront",
    "e_commerce": "topbar_storefront",
    "storefront": "topbar_storefront",
    "store": "topbar_storefront",
    "shop": "topbar_storefront",
    "retail": "topbar_storefront",
    "marketplace": "topbar_storefront",
    "catalog": "topbar_storefront",
    "food_delivery": "topbar_storefront",
    "delivery": "topbar_storefront",
    "topbar": "topbar_storefront",
    "navbar": "topbar_storefront",
    "header_nav": "topbar_storefront",
    # Portal / community equivalents
    "portal": "hybrid_portal",
    "hybrid": "hybrid_portal",
    "community": "hybrid_portal",
    "social": "hybrid_portal",
    "social_network": "hybrid_portal",
    "forum": "hybrid_portal",
    "client_portal": "hybrid_portal",
    "member_portal": "hybrid_portal",
    "real_estate": "hybrid_portal",
    # Editorial / portfolio / landing equivalents
    "editorial": "editorial_showcase",
    "showcase": "editorial_showcase",
    "portfolio": "editorial_showcase",
    "landing": "editorial_showcase",
    "landing_page": "editorial_showcase",
    "brochure": "editorial_showcase",
    "agency": "editorial_showcase",
    "blog": "editorial_showcase",
    "magazine": "editorial_showcase",
    "one_page": "editorial_showcase",
}

DESCRIPTIVE_STYLE_WORDS = {
    "modern",
    "minimal",
    "minimalist",
    "clean",
    "sleek",
    "contemporary",
    "professional",
    "enterprise",
    "responsive",
    "fluid",
    "glass",
    "glassmorphic",
    "flat",
    "futuristic",
    "classic",
    "default",
    "standard",
    "custom",
    "simple",
}


def infer_layout_style_from_context(prompt: str = "", application_category: str = "") -> str:
    ctx = f"{application_category} {prompt}".lower()
    if any(k in ctx for k in ("portfolio", "landing page", "brochure", "personal website", "agency website", "editorial", "blog", "showcase")) and not any(
        k in ctx for k in ("dashboard", "management", "admin", "crm", "erp", "inventory", "saas", "crud")
    ):
        return "editorial_showcase"
    if any(k in ctx for k in ("ecommerce", "e-commerce", "storefront", "shop", "marketplace", "food delivery", "retail", "checkout")) and not any(
        k in ctx for k in ("admin", "inventory", "management system", "erp", "crm")
    ):
        return "topbar_storefront"
    if any(k in ctx for k in ("portal", "social", "community", "forum", "real estate")) and not any(
        k in ctx for k in ("admin dashboard", "erp", "inventory")
    ):
        return "hybrid_portal"
    return "sidebar_workspace"


def normalize_layout_style(
    raw_value: Any,
    *,
    prompt: str = "",
    application_category: str = "",
    default_layout: Optional[str] = None,
    raise_on_unknown: bool = False,
) -> str:
    """
    Normalizes LLM-generated layout strings into one of VALID_LAYOUT_STYLES.
    Maps valid enums, functional layout words (dashboard/ecommerce/portal/portfolio),
    and descriptive aesthetics (modern/minimal/clean/sleek) contextually.
    """
    fallback = default_layout if default_layout in VALID_LAYOUT_STYLES else infer_layout_style_from_context(prompt, application_category)
    if raw_value is None:
        return fallback
    if not isinstance(raw_value, str):
        if raise_on_unknown:
            raise ValueError(f"ui_preferences.layout_style must be a string, got {type(raw_value).__name__}. Allowed: {', '.join(VALID_LAYOUT_STYLES)}")
        return fallback

    cleaned = raw_value.strip()
    if not cleaned:
        return fallback

    token = re.sub(r"[^a-z0-9]+", "_", cleaned.lower()).strip("_")
    if token in LAYOUT_STYLE_ALIASES:
        return LAYOUT_STYLE_ALIASES[token]
    if token in DESCRIPTIVE_STYLE_WORDS:
        return fallback

    # Substring checks for compound phrases like "modern ecommerce storefront" or "minimalist admin dashboard"
    words = [w for w in token.split("_") if w]
    for alias, mapped in LAYOUT_STYLE_ALIASES.items():
        if alias in words or f"_{alias}_" in f"_{token}_":
            return mapped
    if any(adj in words for adj in DESCRIPTIVE_STYLE_WORDS):
        return fallback

    if raise_on_unknown:
        raise ValueError(
            f"Unsupported ui_preferences.layout_style '{raw_value}'. Must be one of: {', '.join(VALID_LAYOUT_STYLES)}"
        )
    return fallback


def normalize_theme_mode(raw_value: Any, bg_hex: str = "#080B14") -> str:
    inferred = "light" if str(bg_hex).upper() in {"#F8FAFC", "#FFFFFF", "#FAF5FF", "#FFFBEB"} else "dark"
    if not raw_value or not isinstance(raw_value, str):
        return inferred
    tok = raw_value.strip().lower()
    if tok in VALID_THEME_MODES:
        return tok
    if "light" in tok or "day" in tok:
        return "light"
    if "dark" in tok or "night" in tok:
        return "dark"
    return inferred


def normalize_density(raw_value: Any) -> str:
    if not raw_value or not isinstance(raw_value, str):
        return "balanced"
    tok = raw_value.strip().lower()
    if tok in VALID_DENSITIES:
        return tok
    if any(k in tok for k in ("compact", "dense", "tight")):
        return "compact"
    if any(k in tok for k in ("spacious", "airy", "relaxed", "comfortable")):
        return "spacious"
    return "balanced"


def _format_validation_errors(exc: Exception) -> List[Dict[str, Any]]:
    if isinstance(exc, ValidationError):
        formatted = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", [])) or "root"
            formatted.append({
                "field": loc,
                "message": err.get("msg", "Invalid value"),
                "type": err.get("type", "validation_error"),
                "input": str(err.get("input", ""))[:120],
            })
        return formatted
    return [{"field": "specification", "message": str(exc), "type": type(exc).__name__, "input": ""}]


def _normalize_llm_spec_payload(
    raw: Dict[str, Any],
    prompt: str,
    *,
    strict_layout: bool = False,
) -> Dict[str, Any]:
    """Coerces compact/flexible local-LLM JSON output into strict ProjectSpecification structure."""
    data = dict(raw or {})
    if "data" in data and isinstance(data["data"], dict):
        data = data["data"]

    brand = str(data.get("brand_name") or data.get("project_name") or _extract_brand_name(prompt, "FORMA App")).strip()
    data["project_name"] = str(data.get("project_name") or brand)
    data["brand_name"] = brand
    data["slug"] = str(data.get("slug") or _slugify(brand))
    data["tagline"] = str(data.get("tagline") or f"{brand} workspace")
    data["description"] = str(data.get("description") or prompt.strip())
    data["project_objective"] = str(data.get("project_objective") or data["description"][:240])
    data["application_category"] = str(data.get("application_category") or "Web Application")

    # Ensure rich domain-tailored palette instead of repeating generic blue (#3867FF) or dated Bootstrap colors (#0056B3/#343A40)
    derived_palette = _extract_color_preferences(prompt).model_dump()
    raw_pal = data.get("color_palette")
    p_low = (prompt or "").lower()
    explicit_blue = any(tok in p_low for tok in ("blue", "cobalt", "navy", "sapphire"))
    generic_or_bootstrap_primary = {"#3867FF", "#0056B3", "#007BFF", "#2563EB", "#3B82F6", "#0D6EFD"}
    bootstrap_neutrals = {"#343A40", "#495057", "#555960", "#6C757D", "#212529", "#ADB5BD"}
    raw_primary = str(raw_pal.get("primary", "")).strip().upper() if isinstance(raw_pal, dict) else ""
    raw_bg = str(raw_pal.get("background", "")).strip().upper() if isinstance(raw_pal, dict) else ""
    if (
        not isinstance(raw_pal, dict)
        or not raw_primary
        or (raw_primary in generic_or_bootstrap_primary and not explicit_blue)
        or raw_bg in bootstrap_neutrals
    ):
        data["color_palette"] = derived_palette
    else:
        merged_pal = {**derived_palette, **{k: v for k, v in raw_pal.items() if isinstance(v, str) and v.strip()}}
        for slot in ("background", "surface", "card", "border", "text", "secondary", "accent"):
            if str(merged_pal.get(slot, "")).strip().upper() in bootstrap_neutrals | generic_or_bootstrap_primary and not explicit_blue:
                merged_pal[slot] = derived_palette[slot]
        data["color_palette"] = merged_pal

    ui_pref = data.get("ui_preferences") if isinstance(data.get("ui_preferences"), dict) else {}
    bg_hex = str((data["color_palette"] or {}).get("background", "#080B14")).upper()
    norm_layout = normalize_layout_style(
        ui_pref.get("layout_style"),
        prompt=prompt,
        application_category=data["application_category"],
        raise_on_unknown=strict_layout,
    )
    norm_theme = normalize_theme_mode(ui_pref.get("theme_mode"), bg_hex=bg_hex)
    norm_density = normalize_density(ui_pref.get("density"))
    data["ui_preferences"] = {
        "layout_style": norm_layout,
        "theme_mode": norm_theme,
        "density": norm_density,
        "visual_style": str(ui_pref.get("visual_style") or "Modern domain-tailored interface with crisp contrast"),
    }

    if not isinstance(data.get("navigation_structure"), dict):
        data["navigation_structure"] = {}
    nav_type = data["navigation_structure"].get("type")
    if nav_type not in {"sidebar", "topbar", "both"}:
        data["navigation_structure"]["type"] = (
            "topbar" if norm_layout in {"topbar_storefront", "editorial_showcase"} else "sidebar"
        )

    # Normalize stack enums from human labels if needed
    fe_raw = str(data.get("frontend_stack") or data.get("frontend_framework") or "").lower()
    data["frontend_stack"] = "html-js" if ("html" in fe_raw and "react" not in fe_raw) else "react-vite"

    be_raw = str(data.get("backend_stack") or data.get("backend_framework") or "").lower()
    if any(k in be_raw for k in ("node", "express", "mern")):
        data["backend_stack"] = "node-express"
    elif any(k in be_raw for k in ("fast", "python", "django", "flask")):
        data["backend_stack"] = "fastapi"
    elif any(k in be_raw for k in ("none", "client", "static")):
        data["backend_stack"] = "none"
    else:
        data["backend_stack"] = data.get("backend_stack") if data.get("backend_stack") in {"node-express", "fastapi", "none"} else "fastapi"

    db_raw = str(data.get("database_type") or "").lower()
    if "mongo" in db_raw:
        data["database_type"] = "mongodb"
    elif "postgre" in db_raw:
        data["database_type"] = "postgresql"
    elif "mysql" in db_raw:
        data["database_type"] = "mysql"
    elif "sqlite" in db_raw:
        data["database_type"] = "sqlite"
    elif "none" in db_raw or data["backend_stack"] == "none":
        data["database_type"] = "none"
    else:
        data["database_type"] = "mongodb"
    if data["backend_stack"] == "none":
        data["needs_backend_scaffolding"] = False
    elif data.get("needs_backend_scaffolding") is False:
        # Keep scaffolding consistent whenever a concrete backend stack was selected
        data["needs_backend_scaffolding"] = True

    # Normalize roles (list[str] -> list[dict]) and expand vague permission aliases into canonical CRUD tokens
    canonical_crud = {"create", "read", "update", "delete", "export", "manage_roles"}
    norm_roles = []
    for idx, r in enumerate(data.get("roles") or ["Admin", "User"]):
        if isinstance(r, str):
            norm_roles.append({
                "name": r,
                "description": f"{r} workspace access",
                "permissions": _derive_role_permissions(r, idx),
                "default_route": "/dashboard",
            })
        elif isinstance(r, dict) and r.get("name"):
            role_item = dict(r)
            raw_perms = [str(p).strip().lower() for p in (role_item.get("permissions") or []) if str(p).strip()]
            derived_perms = _derive_role_permissions(role_item["name"], idx)
            if not raw_perms:
                role_item["permissions"] = derived_perms
            elif any(tok in raw_perms for tok in ("full_access", "all", "*", "admin", "admin_access", "super_admin")):
                role_item["permissions"] = list(dict.fromkeys(["create", "read", "update", "delete", "export", "manage_roles", *raw_perms]))
            elif not any(tok in canonical_crud for tok in raw_perms):
                # Keep LLM's descriptive capabilities while ensuring canonical CRUD checks succeed
                role_item["permissions"] = list(dict.fromkeys([*derived_perms, *raw_perms]))
            else:
                if "read" not in raw_perms:
                    raw_perms.append("read")
                role_item["permissions"] = list(dict.fromkeys(raw_perms))
            norm_roles.append(role_item)
    data["roles"] = norm_roles or [
        {"name": "Admin", "description": "Full access", "permissions": ["create", "read", "update", "delete", "export", "manage_roles"], "default_route": "/dashboard"}
    ]

    role_names = [r["name"] for r in data["roles"]]
    elevated_roles = [
        r["name"]
        for r in data["roles"]
        if any(tok in r["name"].lower() for tok in ("admin", "super", "owner", "manager", "staff", "director", "teacher", "doctor", "hr", "recruiter"))
    ] or role_names[:1]

    # Normalize pages (list[str] -> list[dict]), enforce page-level roles_allowed, and deduplicate colliding routes/components
    norm_pages = []
    seen_page_keys: Dict[str, int] = {}
    seen_routes: set = set()
    for p_item in data.get("pages") or ["Dashboard"]:
        if isinstance(p_item, str):
            pg_obj = {"name": p_item.strip(), "route": "/" + _slugify(p_item), "purpose": f"{p_item} view"}
        elif isinstance(p_item, dict) and p_item.get("name"):
            pg_obj = dict(p_item)
            pg_obj["name"] = str(pg_obj["name"]).strip()
            if not pg_obj.get("route"):
                pg_obj["route"] = "/" + _slugify(pg_obj["name"])
        else:
            continue

        roles_allowed = pg_obj.get("roles_allowed") or []
        pname_low = pg_obj["name"].lower()
        if len(role_names) > 1 and (not roles_allowed or roles_allowed == ["All"]):
            if any(k in pname_low for k in ("admin", "user management", "users", "roles", "settings", "audit", "payroll", "billing", "staff")):
                pg_obj["roles_allowed"] = elevated_roles
            else:
                pg_obj["roles_allowed"] = ["All"]

        comp_key = re.sub(r"[^a-zA-Z0-9]+", "", pg_obj["name"]).lower()
        route_key = str(pg_obj["route"]).strip().lower()
        if comp_key in seen_page_keys:
            existing_pg = norm_pages[seen_page_keys[comp_key]]
            for field_name in ("roles_allowed", "entities_used", "interactive_actions"):
                merged = list(dict.fromkeys((existing_pg.get(field_name) or []) + (pg_obj.get(field_name) or [])))
                if merged:
                    existing_pg[field_name] = merged
            continue
        if route_key in seen_routes:
            pg_obj["route"] = "/" + _slugify(pg_obj["name"])
            if pg_obj["route"].lower() in seen_routes:
                pg_obj["route"] = f"{pg_obj['route']}-{len(norm_pages) + 1}"

        seen_page_keys[comp_key] = len(norm_pages)
        seen_routes.add(str(pg_obj["route"]).strip().lower())
        norm_pages.append(pg_obj)

    if len(norm_pages) > 8:
        kept_pages = norm_pages[:8]
        for extra_pg in norm_pages[8:]:
            extra_ents = set(str(x).lower() for x in (extra_pg.get("entities_used") or []))
            target_pg = next(
                (
                    kp
                    for kp in kept_pages
                    if extra_ents & {str(x).lower() for x in (kp.get("entities_used") or [])}
                ),
                kept_pages[0],
            )
            for field_name in ("roles_allowed", "entities_used", "interactive_actions"):
                merged = list(dict.fromkeys((target_pg.get(field_name) or []) + (extra_pg.get(field_name) or [])))
                if merged:
                    target_pg[field_name] = merged
        norm_pages = kept_pages

    data["pages"] = norm_pages

    # Normalize entities & field types
    valid_field_types = {"text", "number", "email", "date", "select", "boolean", "currency", "status", "url", "textarea"}
    type_aliases = {"string": "text", "str": "text", "int": "number", "integer": "number", "float": "number", "bool": "boolean", "enum": "select", "datetime": "date", "price": "currency", "money": "currency"}
    norm_entities = []
    for ent in data.get("entities") or []:
        if isinstance(ent, str):
            ent = {"name": ent, "plural_name": _pluralize(ent), "fields": []}
        elif isinstance(ent, dict) and ent.get("name"):
            ent = dict(ent)
            ent["plural_name"] = ent.get("plural_name") or _pluralize(ent["name"])
            fixed_fields = []
            for f in ent.get("fields") or []:
                if isinstance(f, str):
                    fn_low = f.strip().lower()
                    inferred_t = "text"
                    if "email" in fn_low:
                        inferred_t = "email"
                    elif any(k in fn_low for k in ("amount", "fee", "price", "cost", "salary", "total", "balance")):
                        inferred_t = "currency"
                    elif any(k in fn_low for k in ("date", "dob", "deadline", "time", "schedule")):
                        inferred_t = "date"
                    elif any(k in fn_low for k in ("status", "state", "grade", "stage")):
                        inferred_t = "status"
                    elif any(k in fn_low for k in ("count", "marks", "score", "credit", "qty", "age", "year")):
                        inferred_t = "number"
                    elif any(k in fn_low for k in ("active", "enabled", "paid", "verified")):
                        inferred_t = "boolean"
                    elif any(k in fn_low for k in ("note", "address", "summary", "description")):
                        inferred_t = "textarea"
                    fixed_fields.append({"name": f.strip(), "type": inferred_t, "required": True})
                elif isinstance(f, dict) and f.get("name"):
                    ft = str(f.get("type", "text")).lower()
                    ft = type_aliases.get(ft, ft)
                    if ft not in valid_field_types:
                        ft = "text"
                    fixed_fields.append({**f, "type": ft})
            ent["fields"] = fixed_fields
            if not ent.get("sample_records") and fixed_fields:
                ent_slug = _slugify(ent["name"])
                statuses = ["Active", "Pending", "Completed"]
                synthesized_rows = []
                for r_idx in range(1, 3):
                    row: Dict[str, Any] = {"id": f"{ent_slug}-{r_idx}"}
                    for f in fixed_fields[:6]:
                        fn = f.get("name", "value")
                        ft = f.get("type", "text")
                        if ft == "status":
                            row[fn] = statuses[(r_idx - 1) % len(statuses)]
                        elif ft in {"number", "currency"}:
                            row[fn] = r_idx * (1250 if ft == "currency" else 10)
                        elif ft == "boolean":
                            row[fn] = r_idx == 1
                        elif ft == "email":
                            row[fn] = f"record{r_idx}@{data.get('slug', 'app')}.org"
                        elif ft == "date":
                            row[fn] = f"2026-0{r_idx}-15"
                        else:
                            row[fn] = f"{ent['name']} Sample {r_idx}"
                    synthesized_rows.append(row)
                ent["sample_records"] = synthesized_rows
        else:
            continue
        norm_entities.append(ent)
    if not norm_entities and data.get("backend_stack") != "none":
        inferred_names = [
            p.get("name")
            for p in norm_pages
            if str(p.get("name", "")).strip().lower() not in {"dashboard", "home", "overview", "analytics"}
        ] or (_extract_feature_phrases(prompt)[:3] or ["Record"])
        for raw_nm in inferred_names[:4]:
            base_nm = _pascal_case_or_title(str(raw_nm)) if "_pascal_case_or_title" in globals() else re.sub(r"[^a-zA-Z0-9]+", " ", str(raw_nm)).strip().title()
            base_nm = (base_nm or "Record").split()[0]
            pl_nm = _pluralize(base_nm)
            flds, smps = _infer_generic_fields(base_nm, pl_nm)
            norm_entities.append({
                "name": base_nm,
                "plural_name": pl_nm,
                "description": f"{pl_nm} records",
                "fields": [f.model_dump() for f in flds],
                "sample_records": smps,
            })
    data["entities"] = norm_entities

    # Repair list/dict structural variants before strict Pydantic validation
    raw_integrations = data.get("integrations")
    if isinstance(raw_integrations, list):
        data["integrations"] = [
            str(item.get("name") or item.get("label") or item) if isinstance(item, dict) else str(item)
            for item in raw_integrations
            if item
        ]
    elif isinstance(raw_integrations, str):
        data["integrations"] = [s.strip() for s in raw_integrations.split(",") if s.strip()]

    raw_workflows = data.get("domain_workflows")
    if isinstance(raw_workflows, list):
        data["domain_workflows"] = [
            str(item.get("name") or item.get("title") or item) if isinstance(item, dict) else str(item)
            for item in raw_workflows
            if item
        ]

    auth_raw = data.get("auth_requirements")
    if isinstance(auth_raw, bool):
        data["auth_requirements"] = {"enabled": auth_raw, "roles": role_names}
    elif isinstance(auth_raw, dict):
        auth_roles = auth_raw.get("roles") or role_names
        if auth_roles and isinstance(auth_roles[0], dict):
            auth_roles = [r.get("name", "User") for r in auth_roles]
        data["auth_requirements"] = {**auth_raw, "roles": [str(r) for r in auth_roles]}

    # Normalize database_requirements & api_requirements from compact forms if missing/stringified
    if isinstance(data.get("database_requirements"), list):
        repaired_dbs = []
        for d in data["database_requirements"]:
            if isinstance(d, str):
                repaired_dbs.append({"name": _slugify(d).replace("-", "_"), "fields": []})
            elif isinstance(d, dict) and d.get("name"):
                repaired_dbs.append(d)
        data["database_requirements"] = repaired_dbs
    elif not data.get("database_requirements") and norm_entities and data["backend_stack"] != "none":
        data["database_requirements"] = [
            {"name": _slugify(e["plural_name"]).replace("-", "_"), "fields": [f["name"] for f in e.get("fields", [])]}
            for e in norm_entities
        ]

    valid_methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
    if isinstance(data.get("api_requirements"), list):
        repaired_apis = []
        for a in data["api_requirements"]:
            if isinstance(a, dict) and a.get("path"):
                m = str(a.get("method", "GET")).upper()
                repaired_apis.append({**a, "method": m if m in valid_methods else "GET"})
        data["api_requirements"] = repaired_apis
    elif not data.get("api_requirements") and norm_entities and data["backend_stack"] != "none":
        apis = []
        for e in norm_entities:
            ep = _slugify(e["plural_name"])
            apis.extend([
                {"method": "GET", "path": f"/api/{ep}", "description": f"List {e['plural_name']}"},
                {"method": "POST", "path": f"/api/{ep}", "description": f"Create {e['name']}"},
            ])
        data["api_requirements"] = apis
    return data


async def analyze_prompt_requirements_async(
    prompt: str,
    provider: Optional[BaseAIProvider] = None,
    style_preferences: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Primary Asynchronous LLM-Powered Structured Requirement Analyzer.
    Normalizes descriptive layout aliases, validates LLM output against ProjectSpecification,
    retries with structured ValidationError feedback on schema failures, and NEVER silently
    replaces a failed live-LLM specification with a generic fallback.
    Falls back to `_build_generic_fallback_specification` ONLY when no AI provider is configured
    (`provider.is_llm == False`).
    """
    active_provider = provider or get_ai_provider()

    if active_provider.is_llm:
        max_attempts = (
            2
            if active_provider.provider_name == "local_llm"
            else max(2, int(getattr(settings, "AI_MAX_RETRIES", 1)) + 1)
        )
        base_prompt = (
            f"User Application Prompt:\n{prompt}\n\n"
            "Analyze every requirement and return ONE valid compact ProjectSpecification JSON object.\n"
            f"IMPORTANT: ui_preferences.layout_style MUST be one of: {', '.join(VALID_LAYOUT_STYLES)}."
        )
        current_prompt = base_prompt
        last_error: Optional[Exception] = None
        last_structured_errors: List[Dict[str, Any]] = []

        for attempt in range(max_attempts):
            try:
                raw_spec = await active_provider.generate_json(
                    prompt=current_prompt,
                    system_prompt=REQUIREMENT_ANALYZER_SYSTEM_PROMPT,
                    schema_model=None,
                    temperature=0.2,
                    max_retries=0,
                )
                normalized = _normalize_llm_spec_payload(raw_spec, prompt, strict_layout=True)
                spec_dict = ProjectSpecification.model_validate(normalized).model_dump()
                spec_dict = _reconcile_requested_stack(spec_dict, prompt)
                spec_dict["analysis_source"] = f"llm:{active_provider.provider_name}"
                spec_dict["missing_llm_warning"] = None
                if not spec_dict.get("slug"):
                    spec_dict["slug"] = _slugify(spec_dict.get("brand_name") or spec_dict.get("project_name", "forma-app"))
                if style_preferences and style_preferences.get("colors"):
                    spec_dict["color_palette"].update(style_preferences["colors"])
                return spec_dict
            except (ValidationError, ValueError, json.JSONDecodeError, Exception) as exc:
                last_error = exc
                last_structured_errors = _format_validation_errors(exc)
                logger.warning(
                    "LLM specification attempt %d/%d failed on %s: %s",
                    attempt + 1,
                    max_attempts,
                    active_provider.provider_name,
                    exc,
                )
                msg_upper = str(exc).upper()
                fatal_provider_tokens = (
                    "RESOURCE_EXHAUSTED",
                    "401",
                    "403",
                    "API_KEY_INVALID",
                    "OLLAMA_TIMEOUT",
                    "TIMED OUT",
                    "OLLAMA_DISCONNECTED",
                    "OLLAMA_UNREACHABLE",
                    "LOST CONNECTION",
                    "MODEL_LOAD_FAILED",
                    "MODEL_NOT_FOUND",
                    "CONTEXT_LENGTH_EXCEEDED",
                )
                if any(tok in msg_upper for tok in fatal_provider_tokens):
                    break
                if attempt + 1 < max_attempts:
                    err_json = json.dumps(last_structured_errors, indent=2)
                    current_prompt = (
                        f"{base_prompt}\n\n"
                        f"PREVIOUS OUTPUT FAILED VALIDATION ON ATTEMPT {attempt + 1}:\n{err_json}\n"
                        "Fix every listed field error. Remember:\n"
                        f"- ui_preferences.layout_style MUST be one of: {', '.join(VALID_LAYOUT_STYLES)}\n"
                        "- ui_preferences.theme_mode MUST be 'dark' or 'light'\n"
                        "Return ONLY valid raw JSON with no markdown fences."
                    )
                    await asyncio.sleep(0.25 * (attempt + 1))

        raise SpecificationValidationError(
            f"LLM provider '{active_provider.provider_name}' failed to produce a valid ProjectSpecification after {attempt + 1} attempt(s): {last_error}",
            provider=active_provider.provider_name,
            attempts=attempt + 1,
            validation_errors=last_structured_errors,
        )

    warning = getattr(active_provider, "reason", None) or (
        "No AI provider configured (local Ollama or cloud key). Used offline generic prompt-parsing fallback."
    )
    spec_dict = _build_generic_fallback_specification(prompt)
    spec_dict["missing_llm_warning"] = warning
    if style_preferences and style_preferences.get("colors"):
        spec_dict["color_palette"].update(style_preferences["colors"])
    return spec_dict


def analyze_prompt_requirements(prompt: str, modification: Optional[str] = None) -> Dict[str, Any]:
    """
    Synchronous compatibility wrapper.
    Uses the configured LLM via asyncio.run when called outside an active event loop.
    Inside an active event loop, callers MUST use `await analyze_prompt_requirements_async(...)`.
    """
    combined = f"{prompt} {modification or ''}".strip()
    provider = get_ai_provider()

    if provider.is_llm:
        try:
            asyncio.get_running_loop()
            logger.warning(
                "analyze_prompt_requirements() called inside an active event loop; use analyze_prompt_requirements_async() instead."
            )
        except RuntimeError:
            spec = asyncio.run(analyze_prompt_requirements_async(combined, provider=provider))
            spec["sections"] = [pg["name"] for pg in spec.get("pages", [])]
            spec["category"] = spec.get("application_category", "web-application")
            spec["prompt"] = prompt
            return spec

    spec = _build_generic_fallback_specification(combined)
    spec["sections"] = [pg["name"] for pg in spec.get("pages", [])]
    spec["category"] = spec.get("application_category", "web-application")
    spec["prompt"] = prompt
    return spec


def generate_website_html(spec: Dict[str, Any]) -> str:
    """
    Builds a genuine interactive, XSS-escaped standalone HTML5 + Tailwind + Vanilla JS
    application from ProjectSpecification (working navigation tabs, search, status filter,
    create/delete/status update, and role switching).
    """
    brand = html_lib.escape(str(spec.get("brand_name") or spec.get("project_name") or "FORMA App"), quote=True)
    category = html_lib.escape(str(spec.get("application_category") or spec.get("category") or "Web Application"), quote=True)
    tagline = html_lib.escape(str(spec.get("tagline") or "Interactive Application"), quote=True)
    colors = spec.get("color_palette") or {}
    primary = html_lib.escape(str(colors.get("primary", "#3867FF")), quote=True)
    bg = html_lib.escape(str(colors.get("background", "#080B14")), quote=True)
    card_bg = html_lib.escape(str(colors.get("card", "#111A30")), quote=True)
    text = html_lib.escape(str(colors.get("text", "#F5F5F7")), quote=True)
    muted = html_lib.escape(str(colors.get("muted", "#8F9CAE")), quote=True)
    border = html_lib.escape(str(colors.get("border", "#252B3A")), quote=True)

    safe_bootstrap = json.dumps({
        "brand": spec.get("brand_name") or "FORMA App",
        "category": spec.get("application_category") or "Application",
        "roles": spec.get("roles") or [{"name": "User"}],
        "pages": spec.get("pages") or [{"name": "Workspace", "route": "/dashboard", "purpose": "Interactive workspace"}],
        "entities": spec.get("entities") or [],
    }).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{brand} — {category}</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="min-h-screen antialiased" style="background:{bg};color:{text};">
  <header id="header" class="sticky top-0 z-40 border-b px-6 py-3.5 backdrop-blur-md" style="border-color:{border};background:{bg}ee;">
    <div class="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-4">
      <div class="flex items-center gap-3">
        <div class="w-8 h-8 rounded-xl flex items-center justify-center font-bold text-white" style="background:{primary};">F</div>
        <div>
          <div class="font-bold text-base leading-tight">{brand}</div>
          <div class="text-[11px]" style="color:{muted};">{category}</div>
        </div>
      </div>
      <nav id="app-nav" class="flex flex-wrap items-center gap-2"></nav>
      <div class="flex items-center gap-2">
        <select id="role-select" class="px-3 py-1.5 rounded-xl text-xs font-semibold border bg-black/20 outline-none" style="border-color:{border};"></select>
      </div>
    </div>
  </header>

  <main class="max-w-7xl mx-auto px-6 py-8 space-y-6">
    <section id="hero" class="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
      <div>
        <h1 id="page-title" class="text-2xl sm:text-3xl font-bold">{brand}</h1>
        <p id="page-desc" class="text-xs mt-1" style="color:{muted};">{tagline}</p>
      </div>
      <button id="open-create-btn" type="button" class="px-4 py-2 rounded-xl text-xs font-semibold text-white cursor-pointer" style="background:{primary};">+ Add Record</button>
    </section>

    <section class="flex flex-wrap items-center gap-3">
      <input id="search-input" type="text" placeholder="Search records..." class="px-3.5 py-2 rounded-xl border bg-black/20 text-xs outline-none w-64" style="border-color:{border};" />
      <div id="kpi-strip" class="flex flex-wrap gap-3 text-xs"></div>
    </section>

    <section class="rounded-2xl border overflow-x-auto" style="background:{card_bg};border-color:{border};">
      <table class="w-full text-left border-collapse text-xs">
        <thead id="table-head" class="border-b bg-black/20" style="border-color:{border};"></thead>
        <tbody id="table-body" class="divide-y divide-white/5"></tbody>
      </table>
    </section>

    <section id="create-panel" class="hidden p-5 rounded-2xl border space-y-3" style="background:{card_bg};border-color:{border};">
      <div class="flex items-center justify-between">
        <h2 class="font-bold text-sm">Create New Record</h2>
        <button id="close-create-btn" type="button" class="text-xs opacity-70 cursor-pointer">Close</button>
      </div>
      <form id="create-form" class="grid grid-cols-1 sm:grid-cols-3 gap-3"></form>
    </section>
  </main>

  <footer id="footer" class="border-t py-6 px-6 text-center text-xs mt-12" style="border-color:{border};color:{muted};">
    {brand} &bull; Interactive Application Runtime
  </footer>

  <script>
    (function() {{
      const BOOT = {safe_bootstrap};
      const state = {{
        pageIdx: 0,
        search: '',
        records: {{}}
      }};
      BOOT.entities.forEach((e, i) => {{ state.records[e.name] = [...(e.sample_records || [])]; }});

      function esc(v) {{
        return String(v ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
      }}

      const nav = document.getElementById('app-nav');
      const roleSelect = document.getElementById('role-select');
      BOOT.roles.forEach(r => {{
        const opt = document.createElement('option');
        opt.value = r.name; opt.textContent = r.name;
        roleSelect.appendChild(opt);
      }});

      function currentEntity() {{
        const pg = BOOT.pages[state.pageIdx] || BOOT.pages[0];
        const used = (pg.entities_used && pg.entities_used[0]) || (BOOT.entities[0] && BOOT.entities[0].name);
        return BOOT.entities.find(e => e.name === used) || BOOT.entities[0];
      }}

      function render() {{
        nav.innerHTML = '';
        BOOT.pages.forEach((pg, idx) => {{
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.textContent = pg.name;
          btn.className = 'px-3 py-1.5 rounded-full text-xs font-semibold cursor-pointer ' + (idx === state.pageIdx ? 'text-white' : 'opacity-75 hover:opacity-100');
          if (idx === state.pageIdx) btn.style.background = '{primary}';
          btn.onclick = () => {{ state.pageIdx = idx; render(); }};
          nav.appendChild(btn);
        }});

        const pg = BOOT.pages[state.pageIdx] || BOOT.pages[0];
        document.getElementById('page-title').textContent = pg.name;
        document.getElementById('page-desc').textContent = pg.purpose || '';

        const ent = currentEntity();
        const thead = document.getElementById('table-head');
        const tbody = document.getElementById('table-body');
        if (!ent) return;

        const rows = (state.records[ent.name] || []).filter(r =>
          !state.search || Object.values(r).some(v => String(v).toLowerCase().includes(state.search))
        );
        document.getElementById('kpi-strip').innerHTML = `<span class="px-3 py-1.5 rounded-xl border border-white/10">Entity: <strong>${{esc(ent.plural_name)}}</strong> (${{rows.length}})</span>`;

        const cols = (ent.fields || []).slice(0, 5);
        thead.innerHTML = '<tr>' + cols.map(c => `<th class="px-4 py-3">${{esc(c.label || c.name)}}</th>`).join('') + '<th class="px-4 py-3 text-right">Action</th></tr>';
        tbody.innerHTML = rows.map(r => (
          '<tr>' +
          cols.map(c => `<td class="px-4 py-3">${{esc(r[c.name] ?? '-')}}</td>`).join('') +
          `<td class="px-4 py-3 text-right"><button data-del="${{esc(r.id)}}" class="text-rose-400 hover:underline cursor-pointer">Delete</button></td>` +
          '</tr>'
        )).join('');

        tbody.querySelectorAll('[data-del]').forEach(b => {{
          b.onclick = () => {{
            state.records[ent.name] = state.records[ent.name].filter(x => x.id !== b.getAttribute('data-del'));
            render();
          }};
        }});
      }}

      document.getElementById('search-input').oninput = (e) => {{ state.search = e.target.value.toLowerCase(); render(); }};
      document.getElementById('open-create-btn').onclick = () => {{
        const ent = currentEntity();
        if (!ent) return;
        const form = document.getElementById('create-form');
        form.innerHTML = (ent.fields || []).slice(0, 4).map(f =>
          `<input name="${{esc(f.name)}}" placeholder="${{esc(f.label || f.name)}}" required class="px-3 py-2 rounded-xl border border-white/15 bg-black/25 text-xs outline-none" />`
        ).join('') + `<button type="submit" class="px-4 py-2 rounded-xl text-xs font-semibold text-white cursor-pointer" style="background:{primary};">Save</button>`;
        form.onsubmit = (ev) => {{
          ev.preventDefault();
          const fd = new FormData(form);
          const item = {{ id: 'id-' + Date.now() }};
          fd.forEach((v, k) => {{ item[k] = v; }});
          state.records[ent.name].unshift(item);
          document.getElementById('create-panel').classList.add('hidden');
          render();
        }};
        document.getElementById('create-panel').classList.remove('hidden');
      }};
      document.getElementById('close-create-btn').onclick = () => document.getElementById('create-panel').classList.add('hidden');

      render();
    }})();
  </script>
</body>
</html>"""


async def modify_website_html_async(
    current_html: str,
    instruction: str,
    selected_element: Optional[Dict[str, Any]] = None,
    provider: Optional[BaseAIProvider] = None,
) -> str:
    """
    LLM-powered context-aware modification for standalone HTML applications.
    """
    active_provider = provider or get_ai_provider()
    if active_provider.is_llm:
        try:
            prompt = (
                f"Modification Instruction: {instruction}\n"
                + (f"Selected Element: {json.dumps(selected_element)}\n" if selected_element else "")
                + f"\nExisting HTML Document:\n{current_html[:24000]}\n\n"
                + "Apply the requested modification preserving existing sections, scripts, and styles."
            )
            updated = await active_provider.generate(
                prompt=prompt,
                system_prompt=HTML_MODIFY_SYSTEM_PROMPT,
                temperature=0.2,
            )
            cleaned = strip_code_fences(updated)
            if "<html" in cleaned.lower() and "</html>" in cleaned.lower():
                return cleaned
        except Exception as exc:
            logger.warning("LLM HTML modification failed, applying safe fallback: %s", exc)

    return modify_website_html(current_html, instruction, selected_element)


def modify_website_html(current_html: str, instruction: str, selected_element: Optional[Dict[str, Any]] = None) -> str:
    """Fallback HTML modifier used when no LLM is available or in standalone HTML sync paths."""
    inst = instruction.lower().strip()
    html_out = current_html or "<!DOCTYPE html><html><body></body></html>"

    if selected_element and selected_element.get("text"):
        target_text = selected_element["text"].strip()
        if target_text and target_text in html_out:
            new_text = re.sub(r"^(change this to|make this)\s*", "", instruction, flags=re.IGNORECASE).strip(' "\'')
            if len(new_text) > 1:
                return html_out.replace(target_text, html_lib.escape(new_text), 1)

    if "pricing" in inst and 'id="pricing"' not in html_out:
        pricing_block = """
  <section id="pricing" class="py-16 px-6 max-w-6xl mx-auto">
    <h2 class="text-2xl font-bold mb-6">Subscription &amp; Pricing Plans</h2>
    <div class="grid grid-cols-1 md:grid-cols-3 gap-6">
      <div class="p-6 rounded-2xl border border-slate-700"><h3 class="font-bold">Starter</h3><p class="text-2xl font-bold mt-2">$29/mo</p></div>
      <div class="p-6 rounded-2xl border border-indigo-500"><h3 class="font-bold">Growth</h3><p class="text-2xl font-bold mt-2">$79/mo</p></div>
      <div class="p-6 rounded-2xl border border-slate-700"><h3 class="font-bold">Enterprise</h3><p class="text-2xl font-bold mt-2">$199/mo</p></div>
    </div>
  </section>"""
        if "<footer" in html_out:
            html_out = html_out.replace("<footer", pricing_block + "\n  <footer", 1)
        elif "</body>" in html_out:
            html_out = html_out.replace("</body>", pricing_block + "\n</body>", 1)
        else:
            html_out = html_out + pricing_block

    return html_out
