from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    name: Optional[str] = Field(None, max_length=120)
    prompt: str = Field(..., min_length=2, max_length=5000)
    framework: str = Field(default="html", description="'html' or 'react'")
    category: Optional[str] = Field(default="saas")
    design_system: Optional[Dict[str, Any]] = None
    specification: Optional[Dict[str, Any]] = None
    html: Optional[str] = None
    files: Optional[Dict[str, str]] = None
    device: Optional[str] = "Desktop"


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=120)
    html: Optional[str] = None
    files: Optional[Dict[str, str]] = None
    design_system: Optional[Dict[str, Any]] = None
    specification: Optional[Dict[str, Any]] = None
    status: Optional[str] = None
    device: Optional[str] = None
    category: Optional[str] = None


class ProjectResponse(BaseModel):
    id: str
    user_id: str
    name: str
    prompt: str
    framework: str = "html"
    category: str = "saas"
    design_system: Dict[str, Any] = Field(default_factory=dict)
    specification: Dict[str, Any] = Field(default_factory=dict)
    html: str = ""
    files: Dict[str, str] = Field(default_factory=dict)
    device: str = "Desktop"
    status: str = "published"
    version: int = 1
    modified_paths: Optional[List[str]] = None
    modification_summary: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ProjectListResponse(BaseModel):
    projects: List[ProjectResponse]
    total: int


class ProjectVersionResponse(BaseModel):
    id: Optional[str] = None
    project_id: str
    version_number: int
    prompt: str
    html: str
    files: Dict[str, str] = Field(default_factory=dict)
    created_at: datetime


class ProjectEditRequest(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=5000)
    selected_element: Optional[Dict[str, Any]] = None


class BuilderStatelessEditRequest(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=5000)
    files: Dict[str, str]
    specification: Optional[Dict[str, Any]] = None
    selected_element: Optional[Dict[str, Any]] = None
    project_id: Optional[str] = None


class GenerationCreateRequest(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=5000)
    framework: str = Field(default="html", description="'html' or 'react'")
    project_id: Optional[str] = None
    style_preferences: Optional[Dict[str, Any]] = None


class GenerationStatusResponse(BaseModel):
    generation_id: str
    status: str
    progress: int
    current_step: str
    error: Optional[str] = None
    project_id: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
