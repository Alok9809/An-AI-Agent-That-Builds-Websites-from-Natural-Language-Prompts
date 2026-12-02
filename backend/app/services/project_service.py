import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import HTTPException, status
from app.db.mongodb import db_manager
from app.schemas.projects import ProjectCreate, ProjectUpdate

logger = logging.getLogger("forma.projects")


class ProjectService:
    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    async def create_project(self, user_id: str, data: ProjectCreate) -> Dict[str, Any]:
        now = self._now()
        project_id = str(uuid.uuid4())
        name = data.name or (data.prompt[:40] + ("..." if len(data.prompt) > 40 else ""))

        html = data.html or ""
        files = data.files or {"index.html": html}

        doc = {
            "id": project_id,
            "user_id": user_id,
            "name": name,
            "prompt": data.prompt,
            "framework": data.framework or "html",
            "category": data.category or "saas",
            "design_system": data.design_system or {},
            "specification": data.specification or {},
            "html": html,
            "files": files,
            "device": data.device or "Desktop",
            "status": "published",
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }

        await db_manager.projects.insert_one(doc)

        # Record initial version 1
        await db_manager.project_versions.insert_one({
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            "version_number": 1,
            "prompt": data.prompt,
            "html": html,
            "files": files,
            "created_at": now,
        })

        return doc

    async def list_projects(self, user_id: str, limit: int = 100, skip: int = 0) -> Dict[str, Any]:
        cursor = db_manager.projects.find({"user_id": user_id}).sort("updated_at", -1)
        all_docs = await cursor.to_list(None)
        total = len(all_docs)
        paged = all_docs[skip : skip + limit] if skip or limit else all_docs
        return {"projects": paged, "total": total}

    async def get_project(self, project_id: str, user_id: str) -> Dict[str, Any]:
        project = await db_manager.projects.find_one({"id": project_id})
        if not project:
            # Fallback check for _id
            project = await db_manager.projects.find_one({"_id": project_id})

        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )

        if project.get("user_id") != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have access to this project.",
            )

        return project

    async def update_project(
        self, project_id: str, user_id: str, update_data: ProjectUpdate, record_version: bool = False, version_prompt: Optional[str] = None
    ) -> Dict[str, Any]:
        existing = await self.get_project(project_id, user_id)
        now = self._now()

        set_fields: Dict[str, Any] = {"updated_at": now}
        new_version = existing.get("version", 1)

        if update_data.name is not None:
            set_fields["name"] = update_data.name
        if update_data.category is not None:
            set_fields["category"] = update_data.category
        if update_data.device is not None:
            set_fields["device"] = update_data.device
        if update_data.status is not None:
            set_fields["status"] = update_data.status
        if update_data.design_system is not None:
            set_fields["design_system"] = update_data.design_system
        if update_data.specification is not None:
            set_fields["specification"] = update_data.specification

        content_changed = False
        if update_data.html is not None and update_data.html != existing.get("html"):
            set_fields["html"] = update_data.html
            content_changed = True
        if update_data.files is not None:
            set_fields["files"] = update_data.files
            content_changed = True

        if record_version or content_changed:
            new_version += 1
            set_fields["version"] = new_version
            html_content = update_data.html if update_data.html is not None else existing.get("html", "")
            files_content = update_data.files if update_data.files is not None else existing.get("files", {})
            v_prompt = version_prompt or f"Update v{new_version}"

            await db_manager.project_versions.insert_one({
                "id": str(uuid.uuid4()),
                "project_id": project_id,
                "version_number": new_version,
                "prompt": v_prompt,
                "html": html_content,
                "files": files_content,
                "created_at": now,
            })

        await db_manager.projects.update_one({"id": project_id}, {"$set": set_fields})
        return await self.get_project(project_id, user_id)

    async def delete_project(self, project_id: str, user_id: str) -> bool:
        await self.get_project(project_id, user_id)
        await db_manager.projects.delete_one({"id": project_id})
        await db_manager.project_versions.delete_many({"project_id": project_id})
        await db_manager.conversations.delete_many({"project_id": project_id})
        return True

    async def duplicate_project(self, project_id: str, user_id: str) -> Dict[str, Any]:
        existing = await self.get_project(project_id, user_id)
        now = self._now()
        new_id = str(uuid.uuid4())

        new_doc = {
            "id": new_id,
            "user_id": user_id,
            "name": f"{existing.get('name', 'Untitled')} (Copy)",
            "prompt": existing.get("prompt", ""),
            "framework": existing.get("framework", "html"),
            "category": existing.get("category", "saas"),
            "design_system": existing.get("design_system", {}),
            "specification": existing.get("specification", {}),
            "html": existing.get("html", ""),
            "files": existing.get("files", {}),
            "device": existing.get("device", "Desktop"),
            "status": "published",
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }

        await db_manager.projects.insert_one(new_doc)
        await db_manager.project_versions.insert_one({
            "id": str(uuid.uuid4()),
            "project_id": new_id,
            "version_number": 1,
            "prompt": "Duplicated from " + existing.get("name", "Project"),
            "html": new_doc["html"],
            "files": new_doc["files"],
            "created_at": now,
        })

        return new_doc

    async def get_history(self, project_id: str, user_id: str) -> List[Dict[str, Any]]:
        await self.get_project(project_id, user_id)
        cursor = db_manager.project_versions.find({"project_id": project_id}).sort("version_number", 1)
        return await cursor.to_list(None)

    async def undo_version(self, project_id: str, user_id: str) -> Dict[str, Any]:
        project = await self.get_project(project_id, user_id)
        current_v = project.get("version", 1)
        if current_v <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No earlier version to undo to.",
            )

        target_v = current_v - 1
        previous_version = await db_manager.project_versions.find_one({
            "project_id": project_id,
            "version_number": target_v,
        })
        if not previous_version:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Version {target_v} not found.",
            )

        now = self._now()
        await db_manager.projects.update_one(
            {"id": project_id},
            {
                "$set": {
                    "html": previous_version.get("html", ""),
                    "files": previous_version.get("files", {}),
                    "version": target_v,
                    "updated_at": now,
                }
            },
        )
        return await self.get_project(project_id, user_id)

    async def redo_version(self, project_id: str, user_id: str) -> Dict[str, Any]:
        project = await self.get_project(project_id, user_id)
        current_v = project.get("version", 1)

        target_v = current_v + 1
        next_version = await db_manager.project_versions.find_one({
            "project_id": project_id,
            "version_number": target_v,
        })
        if not next_version:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No subsequent version to redo to.",
            )

        now = self._now()
        await db_manager.projects.update_one(
            {"id": project_id},
            {
                "$set": {
                    "html": next_version.get("html", ""),
                    "files": next_version.get("files", {}),
                    "version": target_v,
                    "updated_at": now,
                }
            },
        )
        return await self.get_project(project_id, user_id)


project_service = ProjectService()
