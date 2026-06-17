"""
Configuration management — loads from config.yaml + .env
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings


# ─────────────────────────────── YAML config schema ───────────────────────────

class AgentYamlConfig(BaseModel):
    model_name: str = "qwen-max"
    temperature: float = 0.3
    max_retries: int = 3
    notify_on_failure: bool = True


class GitlabYamlConfig(BaseModel):
    watched_projects: list[int] = Field(default_factory=list)
    watched_branches: list[str] = Field(default_factory=lambda: ["main", "develop"])
    default_reviewers: list[str] = Field(default_factory=list)


class PipelineYamlConfig(BaseModel):
    max_log_chars: int = 8000
    error_keywords: list[str] = Field(default_factory=lambda: [
        "ERROR", "FAILED", "Traceback", "Exception", "FATAL",
    ])


class RollbackYamlConfig(BaseModel):
    error_rate_threshold: float = 0.01
    check_interval_seconds: int = 30
    monitor_duration_seconds: int = 600
    prometheus_query: str = (
        'rate(http_requests_total{status=~"5.."}[5m]) '
        '/ rate(http_requests_total[5m])'
    )


class NotificationsYamlConfig(BaseModel):
    enabled_channels: list[str] = Field(default_factory=lambda: ["wecom"])
    level: str = "all"


class YamlConfig(BaseModel):
    agent: AgentYamlConfig = Field(default_factory=AgentYamlConfig)
    gitlab: GitlabYamlConfig = Field(default_factory=GitlabYamlConfig)
    pipeline: PipelineYamlConfig = Field(default_factory=PipelineYamlConfig)
    rollback: RollbackYamlConfig = Field(default_factory=RollbackYamlConfig)
    notifications: NotificationsYamlConfig = Field(default_factory=NotificationsYamlConfig)


# ─────────────────────────────── Env-based settings ───────────────────────────

class Settings(BaseSettings):
    """Settings loaded from environment variables / .env file."""

    # DashScope
    dashscope_api_key: str = ""

    # GitLab
    gitlab_url: str = "https://gitlab.example.com"
    gitlab_token: str = ""

    # Prometheus
    prometheus_url: str = "http://prometheus:9090"

    # Notification webhooks
    wecom_webhook_url: str = ""
    dingtalk_webhook_url: str = ""
    slack_webhook_url: str = ""

    # Webhook server
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 8000
    webhook_secret: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


# ─────────────────────────────── Unified config ──────────────────────────────

class AppConfig:
    """Singleton-ish application config."""

    _instance: AppConfig | None = None

    def __init__(self, config_path: str | Path | None = None):
        self.settings = Settings()
        self.yaml = self._load_yaml(config_path or "config.yaml")

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _load_yaml(path: str | Path) -> YamlConfig:
        p = Path(path)
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                raw: dict[str, Any] = yaml.safe_load(f) or {}
            return YamlConfig(**raw)
        return YamlConfig()

    @classmethod
    def get(cls, config_path: str | Path | None = None) -> AppConfig:
        if cls._instance is None:
            cls._instance = cls(config_path)
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        cls._instance = None

    # ── convenience properties ───────────────────────────────────────────────

    @property
    def model_name(self) -> str:
        return self.yaml.agent.model_name

    @property
    def temperature(self) -> float:
        return self.yaml.agent.temperature

    @property
    def max_log_chars(self) -> int:
        return self.yaml.pipeline.max_log_chars

    @property
    def error_keywords(self) -> list[str]:
        return self.yaml.pipeline.error_keywords
