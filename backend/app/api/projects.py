import io
import json
import zipfile
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from app.api.deps import get_current_user
from app.schemas.projects import (
    ProjectCreate,
    ProjectEditRequest,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdate,
    ProjectVersionResponse,
)
from app.services.ai_builder_service import ai_builder_service
from app.services.project_service import project_service

router = APIRouter(prefix="/api/projects", tags=["projects"])


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    data: ProjectCreate,
    current_user: dict = Depends(get_current_user),
):
    """Creates a new website project under the authenticated user."""
    user_id = str(current_user["_id"])
    project = await project_service.create_project(user_id=user_id, data=data)
    return project


@router.get("", response_model=ProjectListResponse)
async def list_projects(
    limit: int = Query(default=100, ge=1, le=200),
    skip: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """Retrieves all projects owned by the authenticated user."""
    user_id = str(current_user["_id"])
    result = await project_service.list_projects(user_id=user_id, limit=limit, skip=skip)
    return result


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Fetches details of a specific project ensuring user ownership."""
    user_id = str(current_user["_id"])
    return await project_service.get_project(project_id=project_id, user_id=user_id)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: str,
    update_data: ProjectUpdate,
    current_user: dict = Depends(get_current_user),
):
    """Updates a project's metadata or files."""
    user_id = str(current_user["_id"])
    return await project_service.update_project(
        project_id=project_id, user_id=user_id, update_data=update_data
    )


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Permanently deletes a project, its version history, and conversation context."""
    user_id = str(current_user["_id"])
    await project_service.delete_project(project_id=project_id, user_id=user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{project_id}/duplicate", response_model=ProjectResponse)
async def duplicate_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Duplicates an existing project as a fresh project copy."""
    user_id = str(current_user["_id"])
    return await project_service.duplicate_project(project_id=project_id, user_id=user_id)


@router.get("/{project_id}/history", response_model=list[ProjectVersionResponse])
async def get_project_history(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Returns the revision history of this project."""
    user_id = str(current_user["_id"])
    return await project_service.get_history(project_id=project_id, user_id=user_id)


@router.post("/{project_id}/undo", response_model=ProjectResponse)
async def undo_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Reverts to the previous version in the project history."""
    user_id = str(current_user["_id"])
    return await project_service.undo_version(project_id=project_id, user_id=user_id)


@router.post("/{project_id}/redo", response_model=ProjectResponse)
async def redo_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Moves forward to the next version in the project history."""
    user_id = str(current_user["_id"])
    return await project_service.redo_version(project_id=project_id, user_id=user_id)


@router.post("/{project_id}/edit", response_model=ProjectResponse)
async def edit_project_with_ai(
    project_id: str,
    data: ProjectEditRequest,
    current_user: dict = Depends(get_current_user),
):
    """Applies a targeted natural-language modification to an existing project."""
    user_id = str(current_user["_id"])
    return await ai_builder_service.edit_website(
        project_id=project_id,
        user_id=user_id,
        instruction=data.prompt,
        selected_element=data.selected_element,
    )


@router.get("/{project_id}/export/html")
async def export_project_html(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Downloads standalone index.html for production hosting."""
    user_id = str(current_user["_id"])
    project = await project_service.get_project(project_id=project_id, user_id=user_id)
    html_content = project.get("html", "")
    filename = f"{project.get('name', 'forma-website').lower().replace(' ', '-')}.html"

    return Response(
        content=html_content,
        media_type="text/html",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


EXCLUDED_EXPORT_PARTS = {
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".git",
    "dist",
}


def _is_safe_export_path(path: str) -> bool:
    norm = (path or "").replace("\\", "/").strip()
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    if any(p in EXCLUDED_EXPORT_PARTS for p in parts):
        return False
    fname = parts[-1].lower()
    if fname == ".env" or (fname.endswith(".env") and not fname.endswith(".env.example")):
        return False
    if fname.endswith((".pyc", ".log", ".tmp")):
        return False
    return True


@router.get("/{project_id}/export/zip")
async def export_project_zip(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Generates, validates, and downloads a clean, runnable ZIP project archive."""
    user_id = str(current_user["_id"])
    project = await project_service.get_project(project_id=project_id, user_id=user_id)
    name = project.get("name", "forma-website")
    slug = name.lower().replace(" ", "-")

    zip_buffer = io.BytesIO()
    written_count = 0

    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        files = project.get("files") or {}
        if files:
            for fpath, fcontent in files.items():
                if _is_safe_export_path(fpath) and isinstance(fcontent, str):
                    zip_file.writestr(fpath, fcontent)
                    written_count += 1
        if written_count == 0:
            zip_file.writestr("index.html", project.get("html", ""))
            zip_file.writestr(
                "README.md",
                f"# {name}\n\nGenerated by FORMA AI Agent.\n\nOpen `index.html` directly in any web browser, or host on Netlify / Vercel / GitHub Pages.\n"
            )

    # Validate ZIP archive integrity before returning
    zip_buffer.seek(0)
    with zipfile.ZipFile(zip_buffer, "r") as verify_zip:
        corrupt = verify_zip.testzip()
        if corrupt is not None:
            raise HTTPException(status_code=500, detail=f"Generated ZIP failed integrity check at {corrupt}")

    zip_buffer.seek(0)
    filename = f"{slug}-project.zip"

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
