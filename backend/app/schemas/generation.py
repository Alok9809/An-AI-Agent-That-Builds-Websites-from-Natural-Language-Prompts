from typing import Any, Dict, List, Literal, Optional, Tuple
from pydantic import BaseModel, Field

VALID_LAYOUT_STYLES: Tuple[str, ...] = (
    "sidebar_workspace",
    "topbar_storefront",
    "hybrid_portal",
    "editorial_showcase",
)
VALID_THEME_MODES: Tuple[str, ...] = ("dark", "light")
VALID_DENSITIES: Tuple[str, ...] = ("compact", "balanced", "spacious")
VALID_FILE_LAYERS: Tuple[str, ...] = (
    "config",
    "style",
    "data",
    "service",
    "hook",
    "component",
    "page",
    "entry",
    "backend",
    "startup",
    "test",
    "docs",
)
FILE_GENERATION_STATUSES: Tuple[str, ...] = (
    "AI_GENERATED",
    "BASELINE_GENERATED",
    "AI_REPAIRED",
    "BUILD_VERIFIED",
    "FUNCTIONALLY_TESTED",
    "FAILED",
)


class SpecificationValidationError(ValueError):
    """Raised when LLM specification generation fails validation after repair and retry."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "unknown",
        attempts: int = 1,
        validation_errors: Optional[List[Dict[str, Any]]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.attempts = attempts
        self.validation_errors = validation_errors or []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_type": "SpecificationValidationError",
            "message": self.message,
            "provider": self.provider,
            "attempts": self.attempts,
            "validation_errors": self.validation_errors,
        }


class RoleSpec(BaseModel):
    name: str = Field(..., min_length=1)
    description: str = ""
    permissions: List[str] = Field(default_factory=list)
    default_route: str = "/dashboard"


class PageSpec(BaseModel):
    name: str = Field(..., min_length=1)
    route: str = "/"
    purpose: str = ""
    icon: str = "LayoutDashboard"
    roles_allowed: List[str] = Field(default_factory=lambda: ["All"])
    widgets: List[str] = Field(default_factory=list)
    entities_used: List[str] = Field(default_factory=list)
    interactive_actions: List[str] = Field(default_factory=list)


class EntityFieldSpec(BaseModel):
    name: str
    label: Optional[str] = None
    type: Literal["text", "number", "email", "date", "select", "boolean", "currency", "status", "url", "textarea"] = "text"
    required: bool = True
    options: List[str] = Field(default_factory=list)
    example: Optional[Any] = None


class EntitySpec(BaseModel):
    name: str = Field(..., description="Singular PascalCase entity name, e.g. Student, Product, Patient, Job, Deal")
    plural_name: str = Field(..., description="Plural PascalCase entity name, e.g. Students, Products")
    description: str = ""
    fields: List[EntityFieldSpec] = Field(default_factory=list)
    operations: List[str] = Field(default_factory=lambda: ["create", "read", "update", "delete", "search", "filter"])
    sample_records: List[Dict[str, Any]] = Field(default_factory=list)


class ModuleSpec(BaseModel):
    name: str
    description: str = ""
    page_route: Optional[str] = None
    capabilities: List[str] = Field(default_factory=list)


class ColorPaletteSpec(BaseModel):
    primary: str = "#3867FF"
    secondary: str = "#06B6D4"
    accent: str = "#F052C7"
    background: str = "#080B14"
    surface: str = "#0C101D"
    card: str = "#111A30"
    text: str = "#F5F5F7"
    muted: str = "#8F9CAE"
    border: str = "#252B3A"


class TypographySpec(BaseModel):
    heading: str = "Space Grotesk, sans-serif"
    body: str = "Plus Jakarta Sans, sans-serif"
    mono: str = "JetBrains Mono, monospace"


class UIPreferencesSpec(BaseModel):
    layout_style: Literal["sidebar_workspace", "topbar_storefront", "hybrid_portal", "editorial_showcase"] = "sidebar_workspace"
    theme_mode: Literal["dark", "light"] = "dark"
    density: Literal["compact", "balanced", "spacious"] = "balanced"
    visual_style: str = "Modern glassmorphic enterprise UI with crisp borders and high-contrast typography"


class NavigationItemSpec(BaseModel):
    label: str
    route: str
    icon: str = "Circle"
    badge: Optional[str] = None


class NavigationStructureSpec(BaseModel):
    type: Literal["sidebar", "topbar", "both"] = "sidebar"
    items: List[NavigationItemSpec] = Field(default_factory=list)


class DatabaseCollectionSpec(BaseModel):
    name: str
    fields: List[str] = Field(default_factory=list)
    relationships: List[str] = Field(default_factory=list)


class APIEndpointSpec(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str
    description: str = ""
    auth_required: bool = True
    roles: List[str] = Field(default_factory=list)


class AuthRequirementsSpec(BaseModel):
    enabled: bool = True
    roles: List[str] = Field(default_factory=list)
    flows: List[str] = Field(default_factory=lambda: ["login", "register", "role_switch"])
    session_mode: str = "JWT / Session Cookie with Role-Based Access Control"


class ResponsiveDesignSpec(BaseModel):
    breakpoints: List[str] = Field(default_factory=lambda: ["mobile:375px", "tablet:768px", "desktop:1280px"])
    mobile_navigation: str = "Collapsible slide-over drawer"
    adaptive_grids: bool = True


class ProjectSpecification(BaseModel):
    project_name: str
    brand_name: str
    slug: str
    tagline: str
    description: str
    project_objective: str = ""
    application_category: str
    target_users: List[str] = Field(default_factory=list)
    roles: List[RoleSpec] = Field(default_factory=list)
    pages: List[PageSpec] = Field(default_factory=list)
    features_and_modules: List[ModuleSpec] = Field(default_factory=list)
    entities: List[EntitySpec] = Field(default_factory=list)
    ui_preferences: UIPreferencesSpec = Field(default_factory=UIPreferencesSpec)
    color_palette: ColorPaletteSpec = Field(default_factory=ColorPaletteSpec)
    typography: TypographySpec = Field(default_factory=TypographySpec)
    navigation_structure: NavigationStructureSpec = Field(default_factory=NavigationStructureSpec)
    frontend_stack: Literal["react-vite", "html-js"] = "react-vite"
    backend_stack: Literal["node-express", "fastapi", "none"] = "fastapi"
    database_type: Literal["mongodb", "postgresql", "mysql", "sqlite", "none"] = "mongodb"
    frontend_framework: str = "React 19 + Vite + Tailwind CSS"
    backend_framework: str = "FastAPI (Python 3.12)"
    integrations: List[str] = Field(default_factory=list)
    business_logic_rules: List[str] = Field(default_factory=list)
    functional_requirements: List[str] = Field(default_factory=list)
    database_requirements: List[DatabaseCollectionSpec] = Field(default_factory=list)
    api_requirements: List[APIEndpointSpec] = Field(default_factory=list)
    auth_requirements: AuthRequirementsSpec = Field(default_factory=AuthRequirementsSpec)
    responsive_design: ResponsiveDesignSpec = Field(default_factory=ResponsiveDesignSpec)
    domain_workflows: List[str] = Field(default_factory=list)
    needs_backend_scaffolding: bool = True
    analysis_source: str = "llm"
    missing_llm_warning: Optional[str] = None


class PlannedFileSpec(BaseModel):
    path: str
    layer: Literal["config", "style", "data", "service", "hook", "component", "page", "entry", "backend", "startup", "test", "docs"] = "component"
    purpose: str
    depends_on: List[str] = Field(default_factory=list)
    exports: List[str] = Field(default_factory=list)
    required_imports: List[str] = Field(default_factory=list)
    related_entities: List[str] = Field(default_factory=list)
    related_apis: List[str] = Field(default_factory=list)


class ArchitecturePlan(BaseModel):
    project_name: str
    slug: str
    layout_shell: Literal["sidebar_workspace", "topbar_storefront", "hybrid_portal", "editorial_showcase"]
    frontend_stack: Literal["react-vite", "html-js"] = "react-vite"
    backend_stack: Literal["node-express", "fastapi", "none"] = "fastapi"
    database_type: Literal["mongodb", "postgresql", "mysql", "sqlite", "none"] = "mongodb"
    include_backend: bool = True
    directories: List[str] = Field(default_factory=list)
    planned_files: List[PlannedFileSpec] = Field(default_factory=list)
    implementation_order: List[str] = Field(default_factory=list)
    topological_order: List[str] = Field(default_factory=list)
    dependencies: Dict[str, List[str]] = Field(default_factory=dict)
    dependency_health: Dict[str, Any] = Field(default_factory=dict)
    api_contracts: List[Dict[str, Any]] = Field(default_factory=list)
    database_schemas: List[Dict[str, Any]] = Field(default_factory=list)
    shared_state_design: str = ""
    api_integration_notes: str = ""


class FileOperation(BaseModel):
    operation: Literal["create_file", "update_file", "delete_file", "create_directory", "rename_file"]
    path: str = Field(..., min_length=1)
    content: Optional[str] = None
    new_path: Optional[str] = None
    reason: Optional[str] = None


class FileOperationBatch(BaseModel):
    summary: str = ""
    operations: List[FileOperation] = Field(default_factory=list)


class AgentTaskSpec(BaseModel):
    task_id: str
    agent: Literal["planner", "architecture", "frontend", "backend", "integration", "debugging", "testing"]
    title: str
    status: Literal["pending", "in_progress", "completed", "failed", "skipped"] = "pending"
    target_files: List[str] = Field(default_factory=list)
    error: Optional[str] = None
