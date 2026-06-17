"""
Agent Orchestrator — the brain that coordinates all skills.

Receives a pipeline failure event, routes it through the skill chain,
and produces a final result (MR created, notification sent, etc.).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from cicd_agent.config import AppConfig
from cicd_agent.llm.client import DashScopeClient
from cicd_agent.notifications.notifier import Notifier
from cicd_agent.skills.dependency_scanner import DependencyScanner, DependencyReport
from cicd_agent.skills.fix_generator import FixGenerator, FixPatch
from cicd_agent.skills.log_analyzer import FailureAnalysis, FailureType, LogAnalyzer
from cicd_agent.skills.pr_manager import MRResult, PRManager
from cicd_agent.skills.rollback_agent import RollbackAgent, RollbackResult

logger = logging.getLogger(__name__)


@dataclass
class HealingResult:
    """Result of a complete self-healing cycle."""
    pipeline_id: str = ""
    job_name: str = ""
    failure_analysis: FailureAnalysis | None = None
    dependency_reports: list[DependencyReport] = field(default_factory=list)
    fix_patch: FixPatch | None = None
    mr_result: MRResult | None = None
    rollback_result: RollbackResult | None = None
    notifications_sent: list[str] = field(default_factory=list)
    status: str = "pending"  # pending / resolved / degraded / failed / skipped
    elapsed_seconds: float = 0.0
    error: str = ""


class Orchestrator:
    """Main agent orchestrator that coordinates the self-healing pipeline.

    Flow:
    1. Receive pipeline failure event
    2. LogAnalyzer → structured failure analysis
    3. Route based on failure type:
       - dependency_error → DependencyScanner → FixGenerator → PRManager
       - code_error       → FixGenerator → PRManager
       - test_failure     → FixGenerator → PRManager
       - env_error        → notify only (skip auto-fix)
    4. (Optional) RollbackAgent monitors post-fix deployment
    """

    def __init__(self, config: AppConfig | None = None):
        self.config = config or AppConfig.get()

        # Initialize LLM client
        self.llm = DashScopeClient(
            api_key=self.config.settings.dashscope_api_key,
            model_name=self.config.model_name,
            temperature=self.config.temperature,
        )

        # Initialize skills
        self.log_analyzer = LogAnalyzer(
            llm=self.llm,
            error_keywords=self.config.error_keywords,
            max_log_chars=self.config.max_log_chars,
        )
        self.dep_scanner = DependencyScanner(llm=self.llm)
        self.fix_generator = FixGenerator(llm=self.llm)
        self.pr_manager = PRManager(
            gitlab_url=self.config.settings.gitlab_url,
            gitlab_token=self.config.settings.gitlab_token,
            default_reviewers=self.config.yaml.gitlab.default_reviewers,
        )
        self.rollback_agent = RollbackAgent(
            prometheus_url=self.config.settings.prometheus_url,
            error_rate_threshold=self.config.yaml.rollback.error_rate_threshold,
            check_interval=self.config.yaml.rollback.check_interval_seconds,
            monitor_duration=self.config.yaml.rollback.monitor_duration_seconds,
            prometheus_query=self.config.yaml.rollback.prometheus_query,
        )
        self.notifier = Notifier(
            wecom_url=self.config.settings.wecom_webhook_url,
            dingtalk_url=self.config.settings.dingtalk_webhook_url,
            slack_url=self.config.settings.slack_webhook_url,
            enabled_channels=self.config.yaml.notifications.enabled_channels,
        )

    async def handle_pipeline_failure(
        self,
        project_id: int,
        pipeline_id: str,
        job_name: str,
        log_content: str,
        repo_path: str = "",
        deployment_name: str = "",
        namespace: str = "default",
    ) -> HealingResult:
        """Handle a CI pipeline failure end-to-end.

        Args:
            project_id: GitLab project numeric ID.
            pipeline_id: Pipeline identifier.
            job_name: Name of the failed job.
            log_content: Raw build log text.
            repo_path: Local path to the cloned repository (for code fixes).
            deployment_name: K8s deployment name (for rollback monitoring).
            namespace: K8s namespace.

        Returns:
            HealingResult with the complete outcome.
        """
        start = time.monotonic()
        result = HealingResult(pipeline_id=pipeline_id, job_name=job_name)

        try:
            # ── Step 1: Analyze failure ──────────────────────────────────
            logger.info("Step 1: Analyzing build log for pipeline=%s job=%s", pipeline_id, job_name)
            failure = self.log_analyzer.analyze(log_content, pipeline_id, job_name)
            result.failure_analysis = failure
            logger.info("Analysis result: type=%s confidence=%.2f", failure.failure_type, failure.confidence)

            # ── Step 2: Route by failure type ────────────────────────────
            if failure.failure_type == FailureType.ENV_ERROR:
                logger.info("Environment error detected — skipping auto-fix, notifying only")
                result.status = "skipped"
                await self.notifier.send(
                    title=f"[CI Agent] Pipeline {pipeline_id} — Env Error (No Auto-Fix)",
                    body=f"Error: {failure.error_summary}\nSuggestion: {failure.suggestion}",
                    level="warning",
                )
                result.notifications_sent.append("env_error_notification")
                result.elapsed_seconds = time.monotonic() - start
                return result

            # ── Step 3: Dependency path ──────────────────────────────────
            if failure.failure_type == FailureType.DEPENDENCY_ERROR:
                logger.info("Step 2a: Scanning dependencies")
                if repo_path:
                    dep_reports = self.dep_scanner.scan(repo_path)
                    result.dependency_reports = dep_reports
                    logger.info("Found %d dependency files", len(dep_reports))

                    # Find fixable dependency updates
                    for report in dep_reports:
                        outdated = [
                            {"name": d.name, "current_version": d.current_version, "target_version": d.latest_version}
                            for d in report.dependencies
                            if d.is_outdated and d.latest_version
                        ]
                        if outdated:
                            logger.info("Generating dependency fix for %s (%d updates)", report.package_file, len(outdated))
                            patch = self.fix_generator.generate_dependency_fix(
                                repo_path, report.package_file, outdated,
                            )
                            result.fix_patch = patch
                            break

            # ── Step 3b: Code / test fix path ────────────────────────────
            if result.fix_patch is None and repo_path:
                logger.info("Step 2b: Generating code fix")
                patch = self.fix_generator.generate(failure, repo_path)
                result.fix_patch = patch

            # ── Step 4: Create MR ────────────────────────────────────────
            if result.fix_patch and result.fix_patch.fixed_content:
                logger.info("Step 3: Creating Merge Request")
                branch_name = f"auto-fix/{failure.failure_type}-{pipeline_id}-{int(time.time())}"

                mr_result = self.pr_manager.create_mr(
                    project_id=project_id,
                    branch_name=branch_name,
                    fix_content=result.fix_patch.fixed_content,
                    file_path=result.fix_patch.file_path,
                    failure_type=str(failure.failure_type),
                    error_summary=failure.error_summary,
                    suggestion=failure.suggestion,
                    diff=result.fix_patch.diff,
                )
                result.mr_result = mr_result

                if mr_result.success:
                    result.status = "resolved"
                    await self.notifier.send(
                        title=f"[CI Agent] Auto-Fix MR Created for Pipeline {pipeline_id}",
                        body=(
                            f"MR: {mr_result.mr_url}\n"
                            f"Failure: {failure.failure_type} — {failure.error_summary}\n"
                            f"File: {result.fix_patch.file_path}\n"
                            f"Confidence: {result.fix_patch.confidence:.0%}"
                        ),
                        level="info",
                    )
                    result.notifications_sent.append("mr_created")
                elif mr_result.degraded:
                    result.status = "degraded"
                    await self.notifier.send(
                        title=f"[CI Agent] Auto-Fix Patch Saved Locally (Pipeline {pipeline_id})",
                        body=f"MR creation failed. Patch saved locally.\nError: {mr_result.error}",
                        level="warning",
                    )
                    result.notifications_sent.append("degraded_notification")
                else:
                    result.status = "failed"
            else:
                if result.status != "skipped":
                    result.status = "failed"
                    result.error = "Could not generate a fix patch"
                    await self.notifier.send(
                        title=f"[CI Agent] Auto-Fix Failed for Pipeline {pipeline_id}",
                        body=f"Could not generate a fix for: {failure.error_summary}",
                        level="error",
                    )
                    result.notifications_sent.append("fix_failed_notification")

            # ── Step 5: Rollback monitoring (async, non-blocking) ────────
            if deployment_name and result.status == "resolved":
                logger.info("Step 4: Starting rollback monitoring for %s", deployment_name)
                # Fire and forget — don't block the response
                asyncio.create_task(
                    self._monitor_deployment(deployment_name, namespace, pipeline_id)
                )

        except Exception as exc:
            logger.exception("Orchestration error")
            result.status = "failed"
            result.error = f"Orchestration error: {exc}"
            try:
                await self.notifier.send(
                    title=f"[CI Agent] Orchestration Error (Pipeline {pipeline_id})",
                    body=f"Agent encountered an unexpected error: {exc}",
                    level="error",
                )
            except Exception:
                pass

        result.elapsed_seconds = time.monotonic() - start
        logger.info(
            "Healing complete: status=%s elapsed=%.1fs",
            result.status, result.elapsed_seconds,
        )
        return result

    async def _monitor_deployment(
        self, deployment_name: str, namespace: str, pipeline_id: str,
    ) -> None:
        """Background task to monitor a deployment and rollback if needed."""
        try:
            rollback_result = await self.rollback_agent.monitor(deployment_name, namespace)
            if rollback_result.status == "rolled_back":
                await self.notifier.send(
                    title=f"[CI Agent] Auto-Rollback Triggered (Pipeline {pipeline_id})",
                    body=(
                        f"Deployment {deployment_name} was rolled back.\n"
                        f"Error rate: {rollback_result.error_rate:.4f}\n"
                        f"Reason: {rollback_result.reason}"
                    ),
                    level="critical",
                )
            elif rollback_result.status == "rollback_failed":
                await self.notifier.send(
                    title=f"[CI Agent] CRITICAL: Rollback Failed (Pipeline {pipeline_id})",
                    body=(
                        f"Rollback of {deployment_name} FAILED!\n"
                        f"Reason: {rollback_result.reason}\n"
                        f"IMMEDIATE HUMAN INTERVENTION REQUIRED"
                    ),
                    level="critical",
                )
        except Exception as exc:
            logger.exception("Monitoring task error")
            await self.notifier.send(
                title=f"[CI Agent] Monitoring Error (Pipeline {pipeline_id})",
                body=f"Deployment monitoring failed: {exc}",
                level="error",
            )
