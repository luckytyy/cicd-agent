"""
Skill 4: PRManager — Create Merge Requests on GitLab with auto-fix patches.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class MRResult(BaseModel):
    """Result of a merge request creation."""
    success: bool = False
    mr_url: str = ""
    mr_iid: int | None = None
    branch_name: str = ""
    error: str = ""
    degraded: bool = False  # True if fell back to local save


class PRManager:
    """Creates Merge Requests on GitLab containing auto-fix patches.

    Uses python-gitlab to interact with the GitLab API.
    On failure, degrades gracefully by saving the patch locally.
    """

    def __init__(
        self,
        gitlab_url: str,
        gitlab_token: str,
        default_reviewers: list[str] | None = None,
    ):
        self.gitlab_url = gitlab_url.rstrip("/")
        self.gitlab_token = gitlab_token
        self.default_reviewers = default_reviewers or []
        self._gl = None  # Lazy init

    def _get_gitlab(self):
        """Lazy-initialise the Gitlab connection."""
        if self._gl is None:
            import gitlab
            self._gl = gitlab.Gitlab(self.gitlab_url, private_token=self.gitlab_token)
            self._gl.auth()
            logger.info("GitLab connection established: %s", self.gitlab_url)
        return self._gl

    def create_mr(
        self,
        project_id: int,
        branch_name: str,
        fix_content: str,
        file_path: str,
        failure_type: str,
        error_summary: str,
        suggestion: str,
        diff: str = "",
        title_prefix: str = "[Auto-Fix]",
        reviewers: list[str] | None = None,
    ) -> MRResult:
        """Create a Merge Request on GitLab.

        Args:
            project_id: GitLab project numeric ID.
            branch_name: Name for the fix branch.
            fix_content: Fixed file content.
            file_path: Relative path of the file to update.
            failure_type: Type of failure (for MR title/body).
            error_summary: Error summary (for MR body).
            suggestion: Suggested fix (for MR body).
            diff: Unified diff for the MR description.
            title_prefix: Prefix for the MR title.
            reviewers: List of GitLab usernames to assign as reviewers.

        Returns:
            MRResult with the MR URL or error details.
        """
        try:
            gl = self._get_gitlab()
            project = gl.projects.get(project_id)
            default_branch = project.default_branch

            # Create branch from default branch
            try:
                project.branches.create({
                    "branch": branch_name,
                    "ref": default_branch,
                })
                logger.info("Created branch: %s", branch_name)
            except Exception as e:
                if "already exists" in str(e).lower():
                    # Branch already exists, try to use it
                    logger.warning("Branch %s already exists, using it", branch_name)
                else:
                    raise

            # Create / update file on the new branch
            try:
                f = project.files.get(file_path=file_path, ref=branch_name)
                # File exists → update
                f.content = fix_content
                f.save(
                    branch=branch_name,
                    commit_message=f"fix: auto-resolve {failure_type} in {file_path}",
                )
                logger.info("Updated file on branch: %s", file_path)
            except Exception:
                # File doesn't exist → create
                project.files.create({
                    "file_path": file_path,
                    "branch": branch_name,
                    "content": fix_content,
                    "commit_message": f"fix: add auto-fix for {failure_type} in {file_path}",
                })
                logger.info("Created new file on branch: %s", file_path)

            # Create MR
            mr_title = f"{title_prefix} Resolve {failure_type} in CI pipeline"
            mr_body = self._build_mr_body(failure_type, error_summary, suggestion, diff)

            mr = project.mergerequests.create({
                "source_branch": branch_name,
                "target_branch": default_branch,
                "title": mr_title,
                "description": mr_body,
                "remove_source_branch": True,
            })

            # Assign reviewers
            assignee_ids = self._resolve_reviewer_ids(
                project, reviewers or self.default_reviewers,
            )
            if assignee_ids:
                mr.reviewer_ids = assignee_ids
                mr.save()

            logger.info("Created MR !%s: %s", mr.iid, mr.web_url)
            return MRResult(
                success=True,
                mr_url=mr.web_url,
                mr_iid=mr.iid,
                branch_name=branch_name,
            )

        except Exception as exc:
            logger.exception("Failed to create MR on GitLab")
            # Degrade: save patch locally
            return self._save_locally(
                branch_name, fix_content, file_path, failure_type, str(exc),
            )

    def _build_mr_body(
        self, failure_type: str, error_summary: str, suggestion: str, diff: str,
    ) -> str:
        body = f"""\
## Auto-Fix Summary

| Field | Value |
|---|---|
| **Failure Type** | `{failure_type}` |
| **Error Summary** | {error_summary} |
| **Suggested Fix** | {suggestion} |

> This MR was automatically generated by the CI/CD Self-Healing Agent.
> Please review carefully before merging.

"""
        if diff:
            body += f"\n### Diff\n```diff\n{diff[:3000]}\n```\n"
        return body

    def _resolve_reviewer_ids(self, project, usernames: list[str]) -> list[int]:
        """Resolve GitLab usernames to user IDs for MR reviewer assignment."""
        ids: list[int] = []
        for username in usernames:
            try:
                users = project.users.list(username=username)
                if users:
                    ids.append(users[0].id)
                else:
                    logger.warning("Reviewer not found: %s", username)
            except Exception as exc:
                logger.warning("Failed to resolve reviewer %s: %s", username, exc)
        return ids

    def _save_locally(
        self,
        branch_name: str,
        fix_content: str,
        file_path: str,
        failure_type: str,
        error: str,
    ) -> MRResult:
        """Fallback: save the patch locally when GitLab API fails."""
        import os
        from pathlib import Path

        fallback_dir = Path("patches")
        fallback_dir.mkdir(exist_ok=True)
        ts = int(time.time())
        patch_file = fallback_dir / f"{branch_name}_{ts}.patch"
        patch_file.write_text(
            f"# Branch: {branch_name}\n"
            f"# File: {file_path}\n"
            f"# Failure: {failure_type}\n"
            f"# Error: {error}\n"
            f"# ---\n\n{fix_content}",
            encoding="utf-8",
        )
        logger.warning("Saved patch locally as fallback: %s", patch_file)
        return MRResult(
            success=False,
            branch_name=branch_name,
            error=f"GitLab MR creation failed, patch saved to {patch_file}: {error}",
            degraded=True,
        )
