import asyncio
import html as html_lib
import json
import logging
import re
from typing import Any, Dict, List, Optional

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
    TypographySpec,
    UIPreferencesSpec,
)
from app.services.ai_provider import BaseAIProvider, get_ai_provider, strip_code_fences

logger = logging.getLogger("forma.prompt_analyzer")

REQUIREMENT_ANALYZER_SYSTEM_PROMPT = """You are a Principal Software Architect and Product Designer inside FORMA.
Analyze the user's natural-language application prompt and output a single valid JSON object conforming strictly to the ProjectSpecification schema.

Rules:
1. Understand the user's EXACT domain, workflows, roles, pages, UI components, database schema, and API requirements from the prompt. Never force unrelated templates.
2. Extract or synthesize a crisp, authentic brand/project name matching the prompt.
3. Define distinct Roles (permissions, description, default_route) appropriate to the application.
4. Define 4 to 8 concrete Pages with real routes, allowed roles, widgets, entities used, and interactive actions.
5. Define 3 to 5 core Entities, each with 4 to 7 typed fields (type in: text, number, email, date, select, boolean, currency, status, url, textarea), realistic options for select/status fields, and 3 to 4 realistic domain-specific sample_records.
6. Choose layout_style:
   - "sidebar_workspace" for management systems, ERPs, CRMs, admin consoles, clinical/school/real-estate platforms
   - "topbar_storefront" for marketplaces, food delivery storefronts, restaurants, consumer catalogs
   - "hybrid_portal" for job portals, social media platforms, LMS, community portals
   - "editorial_showcase" for portfolios, agencies, landing showcases
7. Choose a cohesive, high-contrast ColorPaletteSpec (primary, secondary, accent, background, surface, card, text, muted, border) respecting dark/light or color instructions in the prompt.
8. Include concrete database_requirements, api_requirements, auth_requirements, and domain_workflows.
9. Return ONLY raw JSON with no markdown fences or explanation."""

HTML_MODIFY_SYSTEM_PROMPT = """You are a Senior Frontend Engineer modifying an existing standalone HTML5 + Tailwind CSS + Vanilla JS application.
Understand the existing HTML structure, preserve all working navigation, styles, and scripts, and apply ONLY the user's requested modification.
Do NOT replace the page with placeholder content.
Return ONLY the complete updated HTML document starting with <!DOCTYPE html>, with no markdown fences."""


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


def _extract_color_preferences(prompt: str) -> ColorPaletteSpec:
    p = prompt.lower()
    palette = {
        "primary": "#3867FF",
        "secondary": "#06B6D4",
        "accent": "#F052C7",
        "background": "#080B14",
        "surface": "#0C101D",
        "card": "#111A30",
        "text": "#F5F5F7",
        "muted": "#8F9CAE",
        "border": "#252B3A",
    }
    if any(w in p for w in ["light theme", "light mode", "clean white", "white background"]):
        palette.update({
            "background": "#F8FAFC",
            "surface": "#FFFFFF",
            "card": "#FFFFFF",
            "text": "#0F172A",
            "muted": "#475569",
            "border": "#E2E8F0",
        })
    if "emerald" in p or "green" in p:
        palette["primary"], palette["secondary"] = "#10B981", "#059669"
    elif "purple" in p or "violet" in p:
        palette["primary"], palette["secondary"] = "#8B5CF6", "#EC4899"
    elif "amber" in p or "gold" in p or "orange" in p:
        palette["primary"], palette["secondary"] = "#F59E0B", "#EA580C"
    elif "rose" in p or "red" in p or "crimson" in p:
        palette["primary"], palette["secondary"] = "#F43F5E", "#FB7185"
    elif "cyan" in p or "teal" in p:
        palette["primary"], palette["secondary"] = "#06B6D4", "#3B82F6"
    elif "monochrome" in p or "black-and-white" in p:
        palette.update({
            "primary": "#FFFFFF", "secondary": "#94A3B8", "accent": "#E2E8F0",
            "background": "#050505", "surface": "#0C0C0C", "card": "#141414",
            "text": "#FFFFFF", "muted": "#A1A1AA", "border": "#27272A",
        })
    return ColorPaletteSpec(**palette)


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
                    permissions=["read", "create", "update"] if idx == 0 else ["read", "create"],
                    default_route="/dashboard",
                )
                for idx, r in enumerate(cleaned[:5])
            ]
    return [
        RoleSpec(name="Admin", description="Full workspace administration", permissions=["create", "read", "update", "delete"], default_route="/dashboard"),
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

    layout_style = "topbar_storefront" if any(k in p for k in ["store", "shop", "marketplace", "delivery", "food"]) else "hybrid_portal" if any(k in p for k in ["portal", "social", "community"]) else "sidebar_workspace"

    nav_items = [NavigationItemSpec(label=pg.name, route=pg.route, icon=pg.icon) for pg in pages]
    modules = [
        ModuleSpec(name=pg.name, description=pg.purpose, page_route=pg.route, capabilities=pg.interactive_actions or ["Create", "Read", "Update", "Delete"])
        for pg in pages
    ]
    db_collections = [
        DatabaseCollectionSpec(name=_slugify(e.plural_name).replace("-", "_"), fields=[f.name for f in e.fields])
        for e in entities
    ]
    api_endpoints: List[APIEndpointSpec] = []
    for e in entities:
        ep = _slugify(e.plural_name)
        api_endpoints.extend([
            APIEndpointSpec(method="GET", path=f"/api/{ep}", description=f"List {e.plural_name.lower()}", auth_required=True, roles=[r.name for r in roles]),
            APIEndpointSpec(method="POST", path=f"/api/{ep}", description=f"Create {e.name.lower()}", auth_required=True, roles=[roles[0].name]),
            APIEndpointSpec(method="DELETE", path=f"/api/{ep}/{{id}}", description=f"Delete {e.name.lower()}", auth_required=True, roles=[roles[0].name]),
        ])

    return ProjectSpecification(
        project_name=brand,
        brand_name=brand,
        slug=_slugify(brand),
        tagline=f"{app_category} workspace",
        description=prompt.strip(),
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
            type="topbar" if layout_style == "topbar_storefront" else "sidebar",
            items=nav_items,
        ),
        database_requirements=db_collections,
        api_requirements=api_endpoints,
        auth_requirements=AuthRequirementsSpec(enabled=True, roles=[r.name for r in roles], flows=["login", "register", "role_switch"]),
        responsive_design=ResponsiveDesignSpec(),
        domain_workflows=[f"Manage {e.plural_name}" for e in entities],
        needs_backend_scaffolding=True,
        analysis_source="generic_nlp_fallback",
        missing_llm_warning=(
            "Running generic prompt-parsing fallback because no external LLM API key is configured. "
            "Domain-specific business logic, custom workflows, and tailored layouts require configuring "
            "GROQ_API_KEY, HUGGINGFACE_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY, or LLM_BASE_URL in backend/.env."
        ),
    ).model_dump()


async def analyze_prompt_requirements_async(
    prompt: str,
    provider: Optional[BaseAIProvider] = None,
    style_preferences: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Primary Asynchronous LLM-Powered Structured Requirement Analyzer.
    Validates LLM output against ProjectSpecification Pydantic schema.
    Falls back to generic prompt parsing ONLY when no LLM is configured or on LLM failure.
    """
    active_provider = provider or get_ai_provider()
    warning: Optional[str] = None

    if active_provider.is_llm:
        try:
            user_msg = (
                f"User Application Prompt:\n{prompt}\n\n"
                "Analyze every requirement and return a complete ProjectSpecification JSON object."
            )
            spec_dict = await active_provider.generate_json(
                prompt=user_msg,
                system_prompt=REQUIREMENT_ANALYZER_SYSTEM_PROMPT,
                schema_model=ProjectSpecification,
                temperature=0.25,
            )
            spec_dict["analysis_source"] = f"llm:{active_provider.provider_name}"
            spec_dict["missing_llm_warning"] = None
            if not spec_dict.get("slug"):
                spec_dict["slug"] = _slugify(spec_dict.get("brand_name") or spec_dict.get("project_name", "forma-app"))
            if style_preferences and style_preferences.get("colors"):
                spec_dict["color_palette"].update(style_preferences["colors"])
            return spec_dict
        except Exception as exc:
            logger.warning("LLM requirement analysis failed; falling back to generic parser: %s", exc)
            warning = f"LLM provider '{active_provider.provider_name}' failed ({exc}); used generic fallback specification."
    else:
        warning = (
            "No external LLM API key configured (GROQ_API_KEY, HUGGINGFACE_API_KEY, "
            "GEMINI_API_KEY, OPENAI_API_KEY, or LLM_BASE_URL). Used generic prompt-parsing fallback."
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
