"""
Server entry — starts the FastAPI webhook server via uvicorn.
"""

from __future__ import annotations

import logging

import uvicorn

from cicd_agent.config import AppConfig

logger = logging.getLogger(__name__)


def run_server(config: AppConfig | None = None) -> None:
    """Start the FastAPI webhook server."""
    config = config or AppConfig.get()

    host = config.settings.webhook_host
    port = config.settings.webhook_port

    logger.info("Starting CI/CD Self-Healing Agent server on %s:%d", host, port)
    logger.info("Webhook endpoint: http://%s:%d/webhook/gitlab", host, port)
    logger.info("Health check:     http://%s:%d/health", host, port)
    logger.info("Manual trigger:   http://%s:%d/api/v1/trigger", host, port)

    uvicorn.run(
        "cicd_agent.api.app:app",
        host=host,
        port=port,
        log_level="info",
        reload=False,
    )
