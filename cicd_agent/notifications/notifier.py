"""
Notification dispatcher — sends alerts via WeCom, DingTalk, and Slack webhooks.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class Notifier:
    """Multi-channel notification dispatcher.

    Supports:
    - WeCom (企业微信) group robot webhook
    - DingTalk (钉钉) group robot webhook
    - Slack incoming webhook
    """

    def __init__(
        self,
        wecom_url: str = "",
        dingtalk_url: str = "",
        slack_url: str = "",
        enabled_channels: list[str] | None = None,
    ):
        self.wecom_url = wecom_url
        self.dingtalk_url = dingtalk_url
        self.slack_url = slack_url
        self.enabled_channels = enabled_channels or []

    async def send(
        self,
        title: str,
        body: str,
        level: str = "info",
    ) -> list[str]:
        """Send a notification to all enabled channels.

        Args:
            title: Notification title / subject.
            body: Notification body text.
            level: Severity level (info / warning / error / critical).

        Returns:
            List of channel names that were successfully notified.
        """
        sent: list[str] = []

        for channel in self.enabled_channels:
            try:
                if channel == "wecom" and self.wecom_url:
                    await self._send_wecom(title, body, level)
                    sent.append("wecom")
                elif channel == "dingtalk" and self.dingtalk_url:
                    await self._send_dingtalk(title, body, level)
                    sent.append("dingtalk")
                elif channel == "slack" and self.slack_url:
                    await self._send_slack(title, body, level)
                    sent.append("slack")
                else:
                    logger.debug("Channel '%s' not configured or not enabled", channel)
            except Exception as exc:
                logger.error("Failed to send notification via %s: %s", channel, exc)

        if not sent:
            logger.warning("No notifications sent — check channel configuration")

        return sent

    async def _send_wecom(self, title: str, body: str, level: str) -> None:
        """Send via WeCom (企业微信) group robot."""
        color_map = {"info": "info", "warning": "warning", "error": "warning", "critical": "warning"}
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "content": (
                    f"**{title}**\n\n"
                    f"{body}\n\n"
                    f"> Level: <font color=\"{color_map.get(level, 'info')}\">{level}</font>"
                ),
            },
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(self.wecom_url, json=payload)
            resp.raise_for_status()
            result = resp.json()
            if result.get("errcode", 0) != 0:
                raise RuntimeError(f"WeCom API error: {result}")
        logger.info("WeCom notification sent: %s", title)

    async def _send_dingtalk(self, title: str, body: str, level: str) -> None:
        """Send via DingTalk (钉钉) group robot."""
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": title,
                "text": f"### {title}\n\n{body}\n\n**Level**: {level}",
            },
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(self.dingtalk_url, json=payload)
            resp.raise_for_status()
            result = resp.json()
            if result.get("errcode", 0) != 0:
                raise RuntimeError(f"DingTalk API error: {result}")
        logger.info("DingTalk notification sent: %s", title)

    async def _send_slack(self, title: str, body: str, level: str) -> None:
        """Send via Slack incoming webhook."""
        color_map = {"info": "#36a64f", "warning": "#ff9900", "error": "#ff0000", "critical": "#cc0000"}
        payload = {
            "attachments": [{
                "color": color_map.get(level, "#36a64f"),
                "title": title,
                "text": body,
                "footer": "CI/CD Self-Healing Agent",
            }],
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(self.slack_url, json=payload)
            resp.raise_for_status()
        logger.info("Slack notification sent: %s", title)
