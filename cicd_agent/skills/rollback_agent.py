"""
Skill 5: RollbackAgent — Monitor post-deployment health and auto-rollback on SLO violations.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class RollbackResult(BaseModel):
    """Result of a rollback check / action."""
    status: str = "healthy"  # healthy / rolled_back / rollback_failed / monitoring_error
    error_rate: float = 0.0
    threshold: float = 0.01
    reason: str = ""
    rollback_output: str = ""
    checks_performed: int = 0


class RollbackAgent:
    """Monitors post-deployment service health via Prometheus metrics
    and triggers automatic rollback when error rates exceed the SLO threshold.

    Supports Kubernetes deployments (via kubectl rollout undo).
    """

    def __init__(
        self,
        prometheus_url: str = "http://prometheus:9090",
        error_rate_threshold: float = 0.01,
        check_interval: int = 30,
        monitor_duration: int = 600,
        prometheus_query: str = "",
    ):
        self.prometheus_url = prometheus_url.rstrip("/")
        self.error_rate_threshold = error_rate_threshold
        self.check_interval = check_interval
        self.monitor_duration = monitor_duration
        self.prometheus_query = prometheus_query or (
            'rate(http_requests_total{status=~"5.."}[5m]) '
            '/ rate(http_requests_total[5m])'
        )

    async def query_error_rate(self) -> float:
        """Query Prometheus for current error rate.

        Returns:
            Error rate as a float between 0.0 and 1.0.
            Returns 0.0 if Prometheus is unreachable (safe default).
        """
        url = f"{self.prometheus_url}/api/v1/query"
        params = {"query": self.prometheus_query}

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                data = resp.json()

            results = data.get("data", {}).get("result", [])
            if not results:
                logger.warning("Prometheus returned no results for query")
                return 0.0

            # Take the first result's value
            value = float(results[0]["value"][1])
            logger.debug("Current error rate: %.4f", value)
            return value

        except httpx.HTTPError as exc:
            logger.error("Prometheus query failed: %s", exc)
            return 0.0  # Assume healthy on monitoring failure

    async def trigger_rollback(self, deployment_name: str, namespace: str = "default") -> RollbackResult:
        """Trigger a Kubernetes deployment rollback.

        Args:
            deployment_name: Name of the K8s deployment to roll back.
            namespace: K8s namespace.

        Returns:
            RollbackResult with rollback status.
        """
        import subprocess

        cmd = [
            "kubectl", "rollout", "undo",
            "deployment", deployment_name,
            "-n", namespace,
        ]
        logger.warning(
            "Triggering rollback: deployment=%s namespace=%s",
            deployment_name, namespace,
        )

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
            output = stdout.decode() + stderr.decode()

            if proc.returncode == 0:
                logger.info("Rollback succeeded: %s", output)
                return RollbackResult(
                    status="rolled_back",
                    reason=f"Error rate exceeded SLO threshold ({self.error_rate_threshold})",
                    rollback_output=output,
                )
            else:
                logger.error("Rollback failed (rc=%d): %s", proc.returncode, output)
                return RollbackResult(
                    status="rollback_failed",
                    reason=f"kubectl returned exit code {proc.returncode}",
                    rollback_output=output,
                )
        except asyncio.TimeoutError:
            return RollbackResult(
                status="rollback_failed",
                reason="Rollback command timed out after 60 seconds",
            )
        except FileNotFoundError:
            return RollbackResult(
                status="rollback_failed",
                reason="kubectl not found — is the Kubernetes CLI installed?",
            )
        except Exception as exc:
            logger.exception("Unexpected error during rollback")
            return RollbackResult(
                status="rollback_failed",
                reason=f"Unexpected error: {exc}",
            )

    async def monitor(
        self,
        deployment_name: str,
        namespace: str = "default",
    ) -> RollbackResult:
        """Monitor deployment health over the configured duration.

        Periodically checks the error rate via Prometheus.
        If the error rate exceeds the SLO threshold for 2 consecutive checks,
        triggers an automatic rollback.

        Args:
            deployment_name: K8s deployment name.
            namespace: K8s namespace.

        Returns:
            Final RollbackResult.
        """
        logger.info(
            "Starting monitoring: deployment=%s, duration=%ds, interval=%ds, threshold=%.4f",
            deployment_name, self.monitor_duration, self.check_interval, self.error_rate_threshold,
        )

        consecutive_violations = 0
        checks = 0
        max_checks = self.monitor_duration // self.check_interval

        for i in range(max_checks):
            checks += 1
            error_rate = await self.query_error_rate()

            if error_rate > self.error_rate_threshold:
                consecutive_violations += 1
                logger.warning(
                    "SLO violation #%d: error_rate=%.4f > threshold=%.4f",
                    consecutive_violations, error_rate, self.error_rate_threshold,
                )

                if consecutive_violations >= 2:
                    logger.error(
                        "2 consecutive SLO violations — triggering rollback",
                    )
                    result = await self.trigger_rollback(deployment_name, namespace)
                    result.error_rate = error_rate
                    result.threshold = self.error_rate_threshold
                    result.checks_performed = checks
                    return result
            else:
                consecutive_violations = 0
                logger.debug(
                    "Check %d/%d: error_rate=%.4f (healthy)",
                    checks, max_checks, error_rate,
                )

            if i < max_checks - 1:
                await asyncio.sleep(self.check_interval)

        return RollbackResult(
            status="healthy",
            error_rate=error_rate if checks > 0 else 0.0,
            threshold=self.error_rate_threshold,
            reason=f"Monitoring completed: {checks} checks, all within SLO",
            checks_performed=checks,
        )
