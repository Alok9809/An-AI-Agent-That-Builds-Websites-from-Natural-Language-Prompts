import json
from typing import Optional
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from app.api.deps import get_current_user
from app.core.config import settings
from app.schemas.projects import (
    BuilderStatelessEditRequest,
    GenerationCreateRequest,
    GenerationStatusResponse,
)
from app.services.ai_builder_service import ai_builder_service
from app.services.ai_provider import get_provider_diagnostics_async
from app.services.auth_service import auth_service

router = APIRouter(prefix="/api/generations", tags=["generations"])


async def get_optional_user(
    request: Request,
    forma_session: Optional[str] = Cookie(None),
    authorization: Optional[str] = Header(None),
) -> Optional[dict]:
    token = forma_session
    if not token and authorization and authorization.startswith("Bearer "):
        token = authorization.split("Bearer ")[1].strip()
    if token:
        try:
            return await auth_service.get_user_by_session(token)
        except Exception:
            return None
    return None


@router.post("", response_model=GenerationStatusResponse, status_code=status.HTTP_201_CREATED)
async def start_generation(
    data: GenerationCreateRequest,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    """Initiates an AI website generation task and returns a generation_id for SSE streaming."""
    user_id = str(current_user["_id"]) if current_user else "guest"
    gen_record = await ai_builder_service.create_generation_record(
        prompt=data.prompt,
        framework=data.framework,
        user_id=user_id,
        project_id=data.project_id,
    )

    return GenerationStatusResponse(
        generation_id=gen_record["generation_id"],
        status=gen_record["status"],
        progress=gen_record["progress"],
        current_step=gen_record["current_step"],
        project_id=gen_record.get("project_id"),
    )


@router.get("/{generation_id}", response_model=GenerationStatusResponse)
async def get_generation_status(generation_id: str):
    """Retrieves current progress and status of a generation."""
    record = await ai_builder_service.get_generation_status(generation_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Generation record not found.",
        )
    return GenerationStatusResponse(
        generation_id=record["generation_id"],
        status=record["status"],
        progress=record["progress"],
        current_step=record["current_step"],
        error=record.get("error"),
        project_id=record.get("project_id"),
        result=record.get("result"),
    )


@router.get("/{generation_id}/stream")
async def stream_generation(
    generation_id: str,
    request: Request,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    """Server-Sent Events endpoint streaming real-time website synthesis progress."""
    record = await ai_builder_service.get_generation_status(generation_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Generation record not found.",
        )

    user_id = str(current_user["_id"]) if current_user else record.get("user_id")

    async def sse_event_generator():
        try:
            async for event in ai_builder_service.stream_generation_events(
                generation_id=generation_id,
                prompt=record["prompt"],
                framework=record.get("framework", "html"),
                user_id=user_id,
                project_id=record.get("project_id"),
            ):
                if await request.is_disconnected():
                    ai_builder_service.cancel_generation(generation_id)
                    break
                payload = json.dumps(event, default=str)
                yield f"data: {payload}\n\n"
        except Exception as e:
            err_payload = json.dumps({"stage": "error", "progress": 0, "message": str(e)}, default=str)
            yield f"data: {err_payload}\n\n"

    return StreamingResponse(
        sse_event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{generation_id}/cancel")
async def cancel_generation(generation_id: str):
    """Cancels an ongoing generation process."""
    success = ai_builder_service.cancel_generation(generation_id)
    return {"status": "cancelled" if success else "not_found", "generation_id": generation_id}


# Diagnostic status endpoint for UI
builder_router = APIRouter(prefix="/api/builder", tags=["builder"])


@builder_router.get("/status")
async def get_builder_ai_status(verify_inference: bool = False):
    """Returns live AI Provider diagnostic info & Ollama model reachability."""
    return await get_provider_diagnostics_async(verify_inference=verify_inference)


@builder_router.post("/verify-model")
async def verify_active_model():
    """Explicitly verifies Ollama/model connectivity AND live inference response."""
    return await get_provider_diagnostics_async(verify_inference=True)


@builder_router.post("/edit")
async def edit_builder_files(data: BuilderStatelessEditRequest):
    """Applies context-aware AI modifications for active workspace files (even before project save)."""
    return await ai_builder_service.edit_stateless_files(
        files=data.files,
        instruction=data.prompt,
        spec=data.specification,
        selected_element=data.selected_element,
        project_id=data.project_id,
    )
