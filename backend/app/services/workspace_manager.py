import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.schemas.generation import FileOperation, FileOperationBatch

logger = logging.getLogger("forma.workspace_manager")

SKIP_READ_DIRS = {
    "node_modules",
    ".git",
    "dist",
    "build",
    "__pycache__",
    ".venv",
    "venv",
    ".pytest_cache",
    ".forma",
}




BLOCKED_PATH_PREFIXES = (".git/", ".git\\", ".forma/", ".forma\\")
BLOCKED_EXACT_NAMES = {".git", ".env"}


class WorkspaceSecurityError(ValueError):
    """Raised when a file operation attempts path traversal or unsafe filesystem access."""


def sanitize_project_id(project_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", (project_id or "").strip())
    if not cleaned or len(cleaned) > 80:
        raise WorkspaceSecurityError(f"Invalid workspace project_id: {project_id!r}")
    return cleaned


def validate_relative_path(rel_path: str) -> str:
    """
    Normalizes and validates a relative path within a generated project workspace.
    Blocks traversal (`..`), drive letters (`C:`), absolute paths, null bytes,
    and writes to `.git` or host `.env`.
    """
    if not rel_path or not isinstance(rel_path, str):
        raise WorkspaceSecurityError("Empty or non-string file path.")
    if "\x00" in rel_path:
        raise WorkspaceSecurityError("Null byte not allowed in path.")

    normalized = rel_path.replace("\\", "/").strip()
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise WorkspaceSecurityError(f"Absolute or drive-qualified path blocked: {rel_path}")

    parts = [p for p in normalized.split("/") if p not in {"", "."}]
    if not parts:
        raise WorkspaceSecurityError(f"Invalid empty relative path: {rel_path}")
    if any(p == ".." for p in parts):
        raise WorkspaceSecurityError(f"Directory traversal ('..') blocked: {rel_path}")

    safe_rel = "/".join(parts)
    lower = safe_rel.lower()
    if any(lower.startswith(prefix) for prefix in BLOCKED_PATH_PREFIXES) or parts[0].lower() in BLOCKED_EXACT_NAMES:
        raise WorkspaceSecurityError(f"Protected path blocked: {safe_rel}")
    return safe_rel


class WorkspaceManager:
    """
    Manages isolated on-disk directories per generated project under `WORKSPACES_DIR`,
    enforces path traversal jails, executes structured LLM `FileOperation` batches,
    and maintains local git checkpoints without touching FORMA's own repository.
    """

    def __init__(self, base_dir: Optional[str] = None):
        raw_base = base_dir or settings.WORKSPACES_DIR or "./workspaces"
        self.base_dir = Path(raw_base).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def get_project_root(self, project_id: str, create: bool = True) -> Path:
        safe_id = sanitize_project_id(project_id)
        root = (self.base_dir / safe_id).resolve()
        try:
            root.relative_to(self.base_dir)
        except ValueError as exc:
            raise WorkspaceSecurityError(f"Workspace path escaped base root: {root}") from exc
        if create:
            root.mkdir(parents=True, exist_ok=True)
        return root

    def resolve_safe_path(self, project_id: str, rel_path: str) -> Tuple[Path, str]:
        root = self.get_project_root(project_id, create=True)
        safe_rel = validate_relative_path(rel_path)
        target = (root / safe_rel).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise WorkspaceSecurityError(f"Resolved path {target} escapes workspace {root}") from exc
        return target, safe_rel

    def apply_operations(
        self,
        project_id: str,
        operations: List[Dict[str, Any]] | FileOperationBatch,
        allow_overwrite: bool = True,
    ) -> Dict[str, Any]:
        """
        Validates and executes a structured batch of filesystem operations
        (`create_file`, `update_file`, `delete_file`, `create_directory`, `rename_file`).
        """
        if isinstance(operations, FileOperationBatch):
            batch = operations
        else:
            batch = FileOperationBatch(operations=[FileOperation.model_validate(op) for op in operations])

        results: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []

        for op in batch.operations:
            try:
                target, safe_rel = self.resolve_safe_path(project_id, op.path)
                if op.operation == "create_directory":
                    target.mkdir(parents=True, exist_ok=True)
                    results.append({"operation": op.operation, "path": safe_rel, "ok": True})

                elif op.operation in {"create_file", "update_file"}:
                    if op.content is None:
                        raise ValueError(f"'{op.operation}' on '{safe_rel}' requires content.")
                    if op.operation == "create_file" and target.exists() and not allow_overwrite:
                        raise FileExistsError(f"File '{safe_rel}' already exists.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(op.content, encoding="utf-8")
                    results.append({
                        "operation": op.operation,
                        "path": safe_rel,
                        "bytes": len(op.content.encode("utf-8")),
                        "ok": True,
                    })

                elif op.operation == "delete_file":
                    if target.exists():
                        if target.is_dir():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    results.append({"operation": op.operation, "path": safe_rel, "ok": True})

                elif op.operation == "rename_file":
                    if not op.new_path:
                        raise ValueError(f"'rename_file' on '{safe_rel}' requires new_path.")
                    new_target, new_rel = self.resolve_safe_path(project_id, op.new_path)
                    if not target.exists():
                        raise FileNotFoundError(f"Source file '{safe_rel}' does not exist for rename.")
                    new_target.parent.mkdir(parents=True, exist_ok=True)
                    target.replace(new_target)
                    results.append({"operation": op.operation, "path": safe_rel, "new_path": new_rel, "ok": True})

            except Exception as exc:
                failed.append({"operation": op.operation, "path": op.path, "error": str(exc), "ok": False})

        return {
            "success": len(failed) == 0,
            "applied": results,
            "failed": failed,
            "workspace_root": str(self.get_project_root(project_id, create=True)),
        }

    def sync_files(
        self,
        project_id: str,
        files: Dict[str, str],
        prune_missing: bool = False,
    ) -> Dict[str, Any]:
        """Writes all project files cleanly into the isolated workspace using validated operations."""
        ops = []
        valid_paths = set()
        for fpath, content in files.items():
            if not isinstance(content, str):
                continue
            ops.append({"operation": "create_file", "path": fpath, "content": content})
            try:
                valid_paths.add(validate_relative_path(fpath))
            except WorkspaceSecurityError:
                pass

        res = self.apply_operations(project_id, ops, allow_overwrite=True)

        if prune_missing and res["success"]:
            root = self.get_project_root(project_id, create=True)
            for disk_file in list(root.rglob("*")):
                if not disk_file.is_file():
                    continue
                rel = disk_file.relative_to(root).as_posix()
                if any(part in SKIP_READ_DIRS for part in rel.split("/")):
                    continue
                if rel == ".gitignore":
                    continue
                if rel not in valid_paths:
                    disk_file.unlink(missing_ok=True)

        return res

    def read_files(self, project_id: str) -> Dict[str, str]:
        """Reads current non-ignored text files from the project workspace."""
        root = self.get_project_root(project_id, create=False)
        if not root.exists():
            return {}
        out: Dict[str, str] = {}
        for item in sorted(root.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(root).as_posix()
            if any(part in SKIP_READ_DIRS for part in rel.split("/")):
                continue
            if rel == ".gitignore":
                continue
            if item.stat().st_size > 512_000:
                continue
            try:
                out[rel] = item.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
        return out

    def create_git_checkpoint(self, project_id: str, message: str = "FORMA checkpoint") -> Dict[str, Any]:
        """
        Creates a local git commit snapshot inside `workspaces/<project_id>/` when `git` is installed.
        Strictly scoped inside the isolated workspace folder (cwd=root).
        """
        root = self.get_project_root(project_id, create=True)
        git_bin = shutil.which("git")
        if not git_bin:
            return {"created": False, "reason": "git executable not available"}

        gitignore = root / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(
                "node_modules/\ndist/\n.venv/\nvenv/\n__pycache__/\n.env\n*.log\n",
                encoding="utf-8",
            )

        def _run_git(args: List[str]) -> subprocess.CompletedProcess:
            return subprocess.run(
                [git_bin, "-c", "commit.gpgsign=false"] + args,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

        try:
            if not (root / ".git").exists():
                _run_git(["init"])
                _run_git(["config", "user.name", "FORMA Agent"])
                _run_git(["config", "user.email", "agent@forma.local"])

            _run_git(["add", "-A"])
            status_proc = _run_git(["status", "--porcelain"])
            if not status_proc.stdout.strip():
                rev = _run_git(["rev-parse", "--short", "HEAD"])
                return {"created": False, "commit": rev.stdout.strip(), "reason": "no_changes"}

            commit_proc = _run_git(["commit", "-m", message[:120]])
            rev = _run_git(["rev-parse", "--short", "HEAD"])
            return {
                "created": commit_proc.returncode == 0,
                "commit": rev.stdout.strip(),
                "message": message,
            }
        except subprocess.TimeoutExpired:
            return {"created": False, "reason": "git_timeout"}


workspace_manager = WorkspaceManager()
