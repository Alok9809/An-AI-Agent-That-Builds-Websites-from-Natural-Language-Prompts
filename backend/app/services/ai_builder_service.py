import asyncio
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import HTTPException, status

from app.core.config import settings
from app.db.mongodb import db_manager
from app.services.agent_orchestrator import AgentOrchestrator
from app.services.ai_provider import get_ai_provider
from app.services.modification_engine import modify_project_files_async
from app.services.project_service import project_service
from app.services.prompt_analyzer import (
    generate_website_html,
    modify_website_html_async,
)
from app.services.workspace_manager import workspace_manager

logger = logging.getLogger("forma.ai_builder")


class AIBuilderService:
    def __init__(self):
        self._active_tasks: Dict[str, asyncio.Task] = {}
        self._cancelled_ids: set[str] = set()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def cancel_generation(self, generation_id: str) -> bool:
        self._cancelled_ids.add(generation_id)
        if generation_id in self._active_tasks:
            task = self._active_tasks[generation_id]
            task.cancel()
            del self._active_tasks[generation_id]
            logger.info("Cancelled generation %s", generation_id)
            return True
        return True

    async def create_generation_record(
        self, prompt: str, framework: str = "react", user_id: Optional[str] = None, project_id: Optional[str] = None
    ) -> Dict[str, Any]:
        now = self._now()
        gen_id = str(uuid.uuid4())
        doc = {
            "generation_id": gen_id,
            "user_id": user_id,
            "project_id": project_id,
            "prompt": prompt,
            "framework": framework,
            "status": "queued",
            "progress": 0,
            "current_step": "Queued for synthesis",
            "error": None,
            "result": None,
            "created_at": now,
            "updated_at": now,
        }
        await db_manager.generations.insert_one(doc)
        return doc

    async def get_generation_status(self, generation_id: str) -> Optional[Dict[str, Any]]:
        return await db_manager.generations.find_one({"generation_id": generation_id})

    async def stream_generation_events(
        self,
        generation_id: str,
        prompt: str,
        framework: str = "react",
        user_id: Optional[str] = None,
        project_id: Optional[str] = None,
        style_preferences: Optional[Dict[str, Any]] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Server-Sent Events generator running the end-to-end 5-stage AI build pipeline:
        1. Structured Requirement Analysis (LLM JSON -> ProjectSpecification)
        2. Dynamic Architecture Planning (LLM JSON -> ArchitecturePlan)
        3. Staged File-by-File Generation (driven by planned_files)
        4. Strict Validation & Auto-Repair (never silently reports complete on invalid code)
        5. Persistence & Completion
        """

        async def update_status(
            status_val: str, progress: int, step: str, result: Optional[Dict[str, Any]] = None, error: Optional[str] = None
        ):
            try:
                await db_manager.generations.update_one(
                    {"generation_id": generation_id},
                    {
                        "$set": {
                            "status": status_val,
                            "progress": progress,
                            "current_step": step,
                            "result": result,
                            "error": error,
                            "updated_at": self._now(),
                        }
                    },
                    upsert=True,
                )
            except Exception as db_exc:
                logger.warning("Non-fatal DB status update error for generation %s: %s", generation_id, db_exc)

        try:
            provider = get_ai_provider()
            p_id = project_id or str(uuid.uuid4())
            orchestrator = AgentOrchestrator(provider=provider)
            final_payload: Optional[Dict[str, Any]] = None

            run_live = bool(getattr(settings, "RUN_LIVE_BUILD_VALIDATION", True))
            in_pytest = bool(os.getenv("PYTEST_CURRENT_TEST"))
            install_deps = run_live and (provider.is_llm or not in_pytest)
            last_db_sync_t = 0.0
            last_db_stage = ""
            async for evt in orchestrator.execute_pipeline(
                project_id=p_id,
                prompt=prompt,
                framework=framework,
                style_preferences=style_preferences,
                run_live_build=run_live,
                install_deps=install_deps,
            ):
                if generation_id in self._cancelled_ids:
                    self._cancelled_ids.discard(generation_id)
                    await update_status("cancelled", 0, "Generation cancelled by user", error="Cancelled")
                    yield {"stage": "cancelled", "progress": 0, "message": "Generation was cancelled by user."}
                    return

                if evt.get("stage") == "_orchestrator_result":
                    final_payload = evt
                    continue

                if evt.get("stage") == "error":
                    await update_status("failed", 0, "Generation failed", error=evt.get("message"))
                    yield evt
                    return

                cur_stage = str(evt.get("stage", "generating"))
                now_t = time.monotonic()
                if cur_stage != last_db_stage or (now_t - last_db_sync_t) >= 4.0:
                    await update_status(cur_stage, int(evt.get("progress", 0)), evt.get("message", ""))
                    last_db_stage = cur_stage
                    last_db_sync_t = now_t
                yield evt

            if not final_payload:
                await update_status("failed", 0, "Orchestrator returned no output", error="Empty orchestrator result")
                yield {"stage": "error", "progress": 0, "message": "Orchestrator finished without output."}
                return

            spec = final_payload["specification"]
            plan = final_payload["architecture_plan"]
            project_files = final_payload["files"]
            validation = final_payload["validation"]
            generated_html = project_files.get("index.html") or generate_website_html(spec)

            # Guard MongoDB 16MB document ceiling: keep full workspace on disk, cap serialized blob if needed
            total_bytes = sum(len(v.encode("utf-8", errors="ignore")) for v in project_files.values())
            persisted_files = project_files
            if total_bytes > 10_000_000:
                persisted_files = {k: v for k, v in project_files.items() if len(v) < 500_000}

            now = self._now()
            brand = spec.get("brand_name") or spec.get("project_name") or "FORMA App"
            p_name = brand if len(brand) <= 40 else brand[:40]

            final_project = {
                "id": p_id,
                "user_id": user_id or "guest",
                "name": p_name,
                "prompt": prompt,
                "framework": framework if framework in {"html", "react"} else ("html" if spec.get("frontend_stack") == "html-js" else "react"),
                "category": spec.get("application_category") or "application",
                "design_system": spec.get("color_palette", {}),
                "specification": spec,
                "architecture_plan": plan,
                "validation": validation,
                "build": final_payload.get("build"),
                "runtime": final_payload.get("runtime"),
                "project_index": final_payload.get("project_index"),
                "file_statuses": final_payload.get("file_statuses", {}),
                "generation_summary": final_payload.get("generation_summary", {}),
                "tasks": final_payload.get("tasks", []),
                "workspace_path": str(workspace_manager.get_project_root(p_id, create=False)),
                "ai_mode": final_payload.get("generation_mode"),
                "missing_llm_warning": spec.get("missing_llm_warning"),
                "html": generated_html,
                "files": persisted_files,
                "device": "Desktop",
                "status": "published",
                "version": 1,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }

            if user_id and user_id != "guest":
                try:
                    if project_id:
                        await db_manager.projects.update_one(
                            {"id": project_id},
                            {
                                "$set": {
                                    "name": p_name,
                                    "category": final_project["category"],
                                    "html": generated_html,
                                    "files": persisted_files,
                                    "design_system": spec.get("color_palette", {}),
                                    "specification": spec,
                                    "updated_at": now,
                                }
                            },
                        )
                    else:
                        db_doc = {**final_project, "created_at": now, "updated_at": now}
                        await db_manager.projects.insert_one(db_doc)
                        await db_manager.project_versions.insert_one({
                            "id": str(uuid.uuid4()),
                            "project_id": p_id,
                            "version_number": 1,
                            "prompt": prompt,
                            "html": generated_html,
                            "files": persisted_files,
                            "created_at": now,
                        })
                except Exception as persist_exc:
                    logger.warning("Non-fatal project persistence warning for %s: %s", p_id, persist_exc)

            await update_status("complete", 100, "Website generation complete!", result=final_project)
            yield {
                "stage": "complete",
                "agent": "testing",
                "progress": 100,
                "message": "Dynamic multi-agent generation complete!",
                "tasks": final_payload.get("tasks", []),
                "data": final_project,
            }

        except asyncio.CancelledError:
            await update_status("cancelled", 0, "Generation cancelled by user", error="Cancelled")
            yield {"stage": "cancelled", "progress": 0, "message": "Generation was cancelled."}
        except Exception as e:
            logger.error("Error during generation pipeline: %s", e, exc_info=True)
            await update_status("failed", 0, "Generation failed", error=str(e))
            yield {"stage": "error", "progress": 0, "message": f"Generation error: {str(e)}"}

    async def edit_website(
        self,
        project_id: str,
        user_id: str,
        instruction: str,
        selected_element: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Applies validated, context-aware modifications on an existing persisted project
        and records a new version.
        """
        project = await project_service.get_project(project_id, user_id)
        current_html = project.get("html", "")
        current_files = dict(project.get("files") or {})
        spec = project.get("specification") or {}

        has_react_files = any(k.endswith(".jsx") or k.endswith(".tsx") for k in current_files)
        modified_paths: list[str] = []
        summary: str = "Applied AI modifications."
        try:
            if has_react_files:
                updated_files, modified_paths, summary = await modify_project_files_async(
                    files=current_files,
                    instruction=instruction,
                    spec=spec,
                    selected_element=selected_element,
                    project_id=project_id,
                )
                updated_html = updated_files.get("index.html") or current_html
            else:
                updated_files = current_files or {"index.html": current_html}
                updated_html = await modify_website_html_async(current_html, instruction, selected_element)
                updated_files["index.html"] = updated_html
                modified_paths = ["index.html"]
                summary = f"Updated index.html for: {instruction[:80]}"
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Project edit failed for %s: %s", project_id, exc, exc_info=True)
            raise HTTPException(
                status_code=422,
                detail=str(exc) or "Modification failed. Please try again.",
            ) from exc

        from app.schemas.projects import ProjectUpdate

        updated_project = await project_service.update_project(
            project_id=project_id,
            user_id=user_id,
            update_data=ProjectUpdate(
                html=updated_html,
                files=updated_files,
            ),
            record_version=True,
            version_prompt=instruction,
        )

        # Sync incremental edit to workspace & record git checkpoint
        try:
            workspace_manager.sync_files(project_id, updated_files)
            workspace_manager.create_git_checkpoint(project_id, f"Edit: {instruction[:60]}")
        except Exception as exc:
            logger.debug("Workspace sync notice on edit: %s", exc)

        return {
            **updated_project,
            "modified_paths": modified_paths,
            "modification_summary": summary,
        }

    async def edit_stateless_files(
        self,
        files: Dict[str, str],
        instruction: str,
        spec: Optional[Dict[str, Any]] = None,
        selected_element: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Context-aware modification endpoint for in-session/guest projects before saving to MongoDB.
        """
        valid_pid: Optional[str] = None
        if project_id:
            try:
                if workspace_manager.get_project_root(project_id, create=False).exists():
                    valid_pid = project_id
            except Exception:
                valid_pid = None

        try:
            updated_files, modified_paths, summary = await modify_project_files_async(
                files=files,
                instruction=instruction,
                spec=spec,
                selected_element=selected_element,
                project_id=valid_pid,
            )
            return {
                "files": updated_files,
                "modified_paths": modified_paths,
                "summary": summary,
                "html": updated_files.get("index.html", ""),
            }
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Stateless edit failed: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=422,
                detail=str(exc) or "Modification failed. Please try again.",
            ) from exc


ai_builder_service = AIBuilderService()
