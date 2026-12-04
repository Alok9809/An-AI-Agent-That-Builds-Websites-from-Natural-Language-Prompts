import re
from typing import Any, Dict, List, Optional
import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.schemas.generation import FileOperation
from app.services.debugging_loop import run_autonomous_debug_loop
from app.services.sandbox_runner import sandbox_runner
from app.services.workspace_manager import WorkspaceSecurityError, workspace_manager

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])


class SyncWorkspaceRequest(BaseModel):
    files: Dict[str, str] = Field(default_factory=dict)
    prune_missing: bool = False


class ApplyOperationsRequest(BaseModel):
    operations: List[FileOperation]


class WorkspaceBuildRequest(BaseModel):
    files: Optional[Dict[str, str]] = None
    install_deps: bool = True
    auto_repair: bool = True


@router.post("/{project_id}/sync")
def sync_workspace_files(project_id: str, data: SyncWorkspaceRequest):
    try:
        res = workspace_manager.sync_files(project_id, data.files, prune_missing=data.prune_missing)
        chk = workspace_manager.create_git_checkpoint(project_id, "Workspace sync")
        return {**res, "checkpoint": chk}
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/files")
def read_workspace_files(project_id: str):
    try:
        files = workspace_manager.read_files(project_id)
        return {"project_id": project_id, "files": files, "count": len(files)}
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{project_id}/operations")
def execute_workspace_operations(project_id: str, data: ApplyOperationsRequest):
    try:
        res = workspace_manager.apply_operations(project_id, [op.model_dump() for op in data.operations])
        if not res["success"]:
            raise HTTPException(status_code=400, detail={"message": "Some file operations failed", "failed": res["failed"]})
        return res
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{project_id}/build")
async def build_workspace_project(project_id: str, data: WorkspaceBuildRequest):
    try:
        files = data.files if data.files is not None else workspace_manager.read_files(project_id)
        if not files:
            raise HTTPException(status_code=404, detail="No files found in workspace to build.")
        if data.auto_repair:
            return await run_autonomous_debug_loop(
                project_id=project_id,
                files=files,
                run_live_build=True,
                install_deps=data.install_deps,
            )
        workspace_manager.sync_files(project_id, files)
        return await sandbox_runner.run_build_validation(project_id, install_deps=data.install_deps)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{project_id}/run")
async def start_workspace_servers(project_id: str, data: Optional[SyncWorkspaceRequest] = None):
    try:
        if data and data.files:
            workspace_manager.sync_files(project_id, data.files)
        return await sandbox_runner.start_project(project_id)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{project_id}/stop")
async def stop_workspace_servers(project_id: str):
    try:
        return await sandbox_runner.stop_project(project_id)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/status")
def get_workspace_status(project_id: str):
    try:
        return sandbox_runner.get_status(project_id)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/preview/{subpath:path}")
@router.get("/{project_id}/preview/")
async def proxy_workspace_preview(project_id: str, request: Request, subpath: str = ""):
    """Proxies HTTP requests safely to the isolated running frontend preview server."""
    status_info = sandbox_runner.get_status(project_id)
    port = status_info.get("frontend_port")
    if not port:
        raise HTTPException(status_code=503, detail="Workspace preview server is not running. Start it via POST /api/workspaces/{id}/run.")

    qs = f"?{request.url.query}" if request.url.query else ""
    target_url = f"http://127.0.0.1:{port}/{subpath}{qs}"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            upstream = await client.get(target_url)

        content_type = upstream.headers.get("content-type", "")
        content = upstream.content
        proxy_prefix = f"/api/workspaces/{project_id}/preview/"

        if "text/html" in content_type.lower():
            html = upstream.text
            # Rewrite root-absolute asset/module references so they don't hit FORMA's own dev server on `/`
            html = re.sub(
                r'((?:src|href)=["\'])/(?!api/workspaces/)([^"\']+["\'])',
                rf"\1{proxy_prefix}\2",
                html,
            )
            if "<base " not in html.lower() and "<head>" in html:
                html = html.replace("<head>", f'<head>\n    <base href="{proxy_prefix}" />', 1)
            content = html.encode("utf-8")

        return Response(
            content=content,
            status_code=upstream.status_code,
            media_type=content_type or None,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Preview upstream unreachable: {exc}") from exc
