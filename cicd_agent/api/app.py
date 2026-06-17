"""
FastAPI Webhook Server — receives GitLab Pipeline events and triggers the agent.

GitLab Webhook Configuration:
  URL: http://<host>:<port>/webhook/gitlab
  Events: Pipeline events (trigger: failed)
  Secret: configured via WEBHOOK_SECRET env var
"""

from __future__ import annotations

import hmac
import hashlib
import logging
import os
from typing import Any

from fastapi import FastAPI, Request, HTTPException, Header
from pydantic import BaseModel

from cicd_agent.agent.orchestrator import Orchestrator, HealingResult
from cicd_agent.config import AppConfig

logger = logging.getLogger(__name__)

app = FastAPI(
    title="CI/CD Self-Healing Agent",
    description="Automatically fixes CI pipeline failures using Tongyi Qianwen",
    version="0.1.0",
)


# ─────────────────────────────── Request / Response schemas ──────────────────

class GitlabPipelineEvent(BaseModel):
    """Simplified GitLab Pipeline webhook payload."""
    object_kind: str = ""
    object_attributes: dict[str, Any] = {}
    project: dict[str, Any] = {}
    user: dict[str, Any] = {}
    commit: dict[str, Any] = {}
    builds: list[dict[str, Any]] = []


class HealingResponse(BaseModel):
    pipeline_id: str = ""
    job_name: str = ""
    status: str = ""
    mr_url: str = ""
    error: str = ""
    elapsed_seconds: float = 0.0


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "0.1.0"
    model: str = ""


# ─────────────────────────────── Endpoints ────────────────────────────────────

@app.get("/health", response_model=HealthResponse)
async def health_check():
    """Health check endpoint."""
    config = AppConfig.get()
    return HealthResponse(
        status="ok",
        version="0.1.0",
        model=config.model_name,
    )


@app.post("/webhook/gitlab", response_model=HealingResponse)
async def gitlab_webhook(
    request: Request,
    x_gitlab_token: str | None = Header(None),
):
    """Receive GitLab Pipeline webhook events.

    Only processes pipeline events where the pipeline status is 'failed'.
    """
    config = AppConfig.get()

    # Verify webhook secret
    if config.settings.webhook_secret:
        if not x_gitlab_token or x_gitlab_token != config.settings.webhook_secret:
            raise HTTPException(status_code=401, detail="Invalid webhook secret")

    body = await request.json()
    logger.info("Received webhook: object_kind=%s", body.get("object_kind"))

    # Only handle pipeline events
    if body.get("object_kind") != "pipeline":
        return HealingResponse(status="ignored", error="Not a pipeline event")

    attrs = body.get("object_attributes", {})
    pipeline_status = attrs.get("status", "")
    pipeline_id = str(attrs.get("id", ""))

    # Only handle failed pipelines
    if pipeline_status != "failed":
        return HealingResponse(
            pipeline_id=pipeline_id,
            status="ignored",
            error=f"Pipeline status is '{pipeline_status}', not 'failed'",
        )

    # Extract project info
    project = body.get("project", {})
    project_id = project.get("id", 0)

    # Check if this project is in the watchlist
    watched = config.yaml.gitlab.watched_projects
    if watched and project_id not in watched:
        return HealingResponse(
            pipeline_id=pipeline_id,
            status="ignored",
            error=f"Project {project_id} not in watchlist",
        )

    # Find the first failed job
    builds = body.get("builds", [])
    failed_job = None
    for build in builds:
        if build.get("status") == "failed":
            failed_job = build
            break

    if not failed_job:
        return HealingResponse(
            pipeline_id=pipeline_id,
            status="ignored",
            error="No failed jobs found in pipeline",
        )

    job_name = failed_job.get("name", "unknown")
    job_id = failed_job.get("id", 0)

    logger.info(
        "Processing failed pipeline: project=%s pipeline=%s job=%s",
        project_id, pipeline_id, job_name,
    )

    # Fetch the job log from GitLab
    log_content = await _fetch_job_log(config, project_id, job_id)

    # Clone the repo to a temp directory so FixGenerator can read source files
    repo_path = await _clone_repo(config, project_id)

    # Trigger the orchestrator
    orchestrator = Orchestrator(config)
    result = await orchestrator.handle_pipeline_failure(
        project_id=project_id,
        pipeline_id=pipeline_id,
        job_name=job_name,
        log_content=log_content,
        repo_path=repo_path,
    )

    return HealingResponse(
        pipeline_id=pipeline_id,
        job_name=job_name,
        status=result.status,
        mr_url=result.mr_result.mr_url if result.mr_result else "",
        error=result.error,
        elapsed_seconds=result.elapsed_seconds,
    )


@app.post("/api/v1/trigger", response_model=HealingResponse)
async def manual_trigger(
    project_id: int,
    pipeline_id: str,
    job_name: str,
    log_content: str = "",
    repo_path: str = "",
):
    """Manual trigger endpoint for testing or CLI integration.

    Accepts pipeline failure details directly and invokes the agent.
    """
    config = AppConfig.get()
    orchestrator = Orchestrator(config)

    result = await orchestrator.handle_pipeline_failure(
        project_id=project_id,
        pipeline_id=pipeline_id,
        job_name=job_name,
        log_content=log_content,
        repo_path=repo_path,
    )

    return HealingResponse(
        pipeline_id=pipeline_id,
        job_name=job_name,
        status=result.status,
        mr_url=result.mr_result.mr_url if result.mr_result else "",
        error=result.error,
        elapsed_seconds=result.elapsed_seconds,
    )


# ─────────────────────────────── Helpers ─────────────────────────────────────

async def _fetch_job_log(config: AppConfig, project_id: int, job_id: int) -> str:
    """Fetch job log from GitLab API."""
    import gitlab

    try:
        gl = gitlab.Gitlab(config.settings.gitlab_url, private_token=config.settings.gitlab_token)
        gl.auth()
        project = gl.projects.get(project_id)
        job = project.jobs.get(job_id)
        log = job.trace()  # Returns the raw log
        if isinstance(log, bytes):
            log = log.decode("utf-8", errors="replace")
        return log
    except Exception as exc:
        logger.error("Failed to fetch job log from GitLab: %s", exc)
        return f"Failed to fetch log: {exc}"


async def _clone_repo(config: AppConfig, project_id: int) -> str:
    """Clone the GitLab project to a temp directory for source file access."""
    import subprocess
    import tempfile
    import gitlab

    try:
        gl = gitlab.Gitlab(config.settings.gitlab_url, private_token=config.settings.gitlab_token)
        gl.auth()
        project = gl.projects.get(project_id)
        # Replace internal Docker hostname with external accessible URL
        clone_url = project.http_url_to_repo
        # Replace internal hostname (e.g., 'gitlab') with the configured GitLab URL host
        from urllib.parse import urlparse
        parsed = urlparse(config.settings.gitlab_url)
        gitlab_host = parsed.netloc or parsed.path  # e.g., 'localhost:8929'
        parsed_clone = urlparse(clone_url)
        clone_url = clone_url.replace(parsed_clone.netloc, gitlab_host, 1)
        # Inject token for auth
        clone_url = clone_url.replace(
            "://", f"://oauth2:{config.settings.gitlab_token}@", 1
        )

        repo_dir = tempfile.mkdtemp(prefix=f"cicd-agent-{project_id}-")
        logger.info("Cloning %s to %s", project.path_with_namespace, repo_dir)

        env = {k: v for k, v in __import__('os').environ.items()
               if k.upper() not in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY')}
        env['NO_PROXY'] = '*'
        env['GIT_TERMINAL_PROMPT'] = '0'

        subprocess.run(
            ["git", "clone", "--depth", "1", clone_url, repo_dir],
            check=True, capture_output=True, timeout=60, env=env,
        )
        logger.info("Clone successful: %s", repo_dir)
        return repo_dir
    except Exception as exc:
        logger.error("Failed to clone repo: %s", exc)
        return ""
