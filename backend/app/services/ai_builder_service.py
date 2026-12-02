import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import HTTPException, status

from app.db.mongodb import db_manager
from app.services.ai_provider import get_ai_provider
from app.services.architecture_planner import plan_architecture_async
from app.services.code_generator import generate_project_staged_async
from app.services.modification_engine import modify_project_files_async
from app.services.project_service import project_service
from app.services.prompt_analyzer import (
    analyze_prompt_requirements_async,
    generate_website_html,
    modify_website_html_async,
)

logger = logging.getLogger("forma.ai_builder")


class AIBuilderService:
    def __init__(self):
        self._active_tasks: Dict[str, asyncio.Task] = {}

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def cancel_generation(self, generation_id: str) -> bool:
        if generation_id in self._active_tasks:
            task = self._active_tasks[generation_id]
            task.cancel()
            del self._active_tasks[generation_id]
            logger.info("Cancelled generation %s", generation_id)
            return True
        return False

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
            )

        try:
            provider = get_ai_provider()

            # Stage 1: Structured Requirement Analysis (15%)
            mode_label = f"{provider.provider_name} ({provider.model_name})" if provider.is_llm else "Generic Offline Fallback"
            yield {
                "stage": "analyzing",
                "progress": 15,
                "message": f"Analyzing requirements via {mode_label}...",
            }
            await update_status("analyzing", 15, "Analyzing structured requirements")

            spec = await analyze_prompt_requirements_async(
                prompt=prompt,
                provider=provider,
                style_preferences=style_preferences,
            )

            # Stage 2: Dynamic Architecture Planning (35%)
            pages_list = [pg.get("name") for pg in spec.get("pages", [])]
            roles_list = [r.get("name") for r in spec.get("roles", [])]
            yield {
                "stage": "planning",
                "progress": 35,
                "message": f"Planned {spec.get('brand_name')} ({spec.get('application_category')})...",
                "data": {
                    "sections": pages_list,
                    "roles": roles_list,
                    "entities": [e.get("name") for e in spec.get("entities", [])],
                    "specification": spec,
                },
            }
            await update_status("planning", 35, "Planning dynamic application architecture")

            plan = await plan_architecture_async(spec=spec, provider=provider)

            # Stage 3: Design System & File Manifest (50%)
            yield {
                "stage": "designing",
                "progress": 50,
                "message": f"Architected {len(plan.get('planned_files', []))} files ({plan.get('layout_shell')})...",
                "data": {
                    "palette": spec.get("color_palette"),
                    "architecture_plan": plan,
                },
            }
            await update_status("designing", 50, "Synthesizing design tokens & file manifest")

            # Stage 4: Staged File-by-File Generation (55% - 88%)
            file_events: list[tuple[str, str]] = []

            async def _collect_file(fpath: str, content: str):
                file_events.append((fpath, content))

            yield {
                "stage": "generating",
                "progress": 60,
                "message": "Generating multi-file React + Backend source code...",
            }
            await update_status("generating", 60, "Generating multi-file source code")

            gen_output = await generate_project_staged_async(
                prompt=prompt,
                spec=spec,
                plan=plan,
                provider=provider,
                on_file_generated=_collect_file,
            )
            project_files = gen_output["files"]
            validation = gen_output["validation"]

            total_files = max(1, len(file_events) or len(project_files))
            iter_items = file_events if file_events else list(project_files.items())
            for idx, (fpath, fcontent) in enumerate(iter_items, start=1):
                yield {
                    "stage": "generating_files",
                    "progress": min(88, 62 + int(26 * (idx / total_files))),
                    "message": f"Generated {fpath}",
                    "file": {"path": fpath, "size": len(fcontent)},
                }

            # Stage 5: Validation Gate (92%)
            yield {
                "stage": "validating",
                "progress": 92,
                "message": "Validating syntax, imports, exports, and dependencies...",
                "data": {"validation": validation},
            }
            await update_status("validating", 92, "Validating generated project")

            if not validation.get("valid", False):
                err_summary = "; ".join(f"{e.get('file')}: {e.get('error')}" for e in (validation.get("errors") or [])[:4])
                await update_status("failed", 0, "Validation failed", error=err_summary)
                yield {
                    "stage": "error",
                    "progress": 0,
                    "message": f"Generated project failed validation: {err_summary}",
                    "data": {"validation": validation},
                }
                return

            generated_html = project_files.get("index.html") or generate_website_html(spec)

            # Stage 6: Completion (100%)
            now = self._now()
            p_id = project_id or str(uuid.uuid4())
            brand = spec.get("brand_name") or spec.get("project_name") or "FORMA App"
            p_name = brand if len(brand) <= 40 else brand[:40]

            final_project = {
                "id": p_id,
                "user_id": user_id or "guest",
                "name": p_name,
                "prompt": prompt,
                "framework": framework if framework in {"html", "react"} else "react",
                "category": spec.get("application_category") or "application",
                "design_system": spec.get("color_palette", {}),
                "specification": spec,
                "architecture_plan": plan,
                "validation": validation,
                "ai_mode": gen_output.get("generation_mode"),
                "missing_llm_warning": spec.get("missing_llm_warning"),
                "html": generated_html,
                "files": project_files,
                "device": "Desktop",
                "status": "published",
                "version": 1,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }

            if user_id and user_id != "guest":
                if project_id:
                    await db_manager.projects.update_one(
                        {"id": project_id},
                        {
                            "$set": {
                                "name": p_name,
                                "category": final_project["category"],
                                "html": generated_html,
                                "files": project_files,
                                "design_system": spec.get("color_palette", {}),
                                "specification": spec,
                                "updated_at": now,
                            }
                        },
                    )
                else:
                    await db_manager.projects.insert_one(final_project)
                    await db_manager.project_versions.insert_one({
                        "id": str(uuid.uuid4()),
                        "project_id": p_id,
                        "version_number": 1,
                        "prompt": prompt,
                        "html": generated_html,
                        "files": project_files,
                        "created_at": now,
                    })

            await update_status("complete", 100, "Website generation complete!", result=final_project)
            yield {
                "stage": "complete",
                "progress": 100,
                "message": "Dynamic application generation complete!",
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
        try:
            if has_react_files:
                updated_files, _modified_paths, _summary = await modify_project_files_async(
                    files=current_files,
                    instruction=instruction,
                    spec=spec,
                    selected_element=selected_element,
                )
                updated_html = updated_files.get("index.html") or current_html
            else:
                updated_files = current_files or {"index.html": current_html}
                updated_html = await modify_website_html_async(current_html, instruction, selected_element)
                updated_files["index.html"] = updated_html
        except RuntimeError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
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

        return updated_project

    async def edit_stateless_files(
        self,
        files: Dict[str, str],
        instruction: str,
        spec: Optional[Dict[str, Any]] = None,
        selected_element: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Context-aware modification endpoint for in-session/guest projects before saving to MongoDB.
        """
        try:
            updated_files, modified_paths, summary = await modify_project_files_async(
                files=files,
                instruction=instruction,
                spec=spec,
                selected_element=selected_element,
            )
            return {
                "files": updated_files,
                "modified_paths": modified_paths,
                "summary": summary,
                "html": updated_files.get("index.html", ""),
            }
        except RuntimeError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc


ai_builder_service = AIBuilderService()
