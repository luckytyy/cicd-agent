"""
Tests for the Orchestrator (integration-level, with mocked LLM and GitLab).
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from cicd_agent.agent.orchestrator import Orchestrator, HealingResult
from cicd_agent.config import AppConfig


SAMPLE_LOG = """
[12:00:01] $ npm install
[12:00:30] npm ERR! code ERESOLVE
[12:00:30] npm ERR! ERESOLVE could not resolve
[12:00:31] npm ERR! Fix the upstream dependency conflict
[12:00:31] ERROR: Job failed with exit code 1
"""


@pytest.fixture(autouse=True)
def reset_config():
    AppConfig.reset()
    yield
    AppConfig.reset()


@pytest.fixture
def config(tmp_path):
    # Write a minimal .env and config.yaml for testing
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DASHSCOPE_API_KEY=sk-test-key\n"
        "GITLAB_URL=https://gitlab.example.com\n"
        "GITLAB_TOKEN=fake-token\n"
    )
    yaml_file = tmp_path / "config.yaml"
    yaml_file.write_text(json.dumps({
        "agent": {"model_name": "qwen-max", "temperature": 0.3},
        "pipeline": {"max_log_chars": 8000},
    }))

    import os
    os.environ["DASHSCOPE_API_KEY"] = "sk-test-key"
    os.environ["GITLAB_URL"] = "https://gitlab.example.com"
    os.environ["GITLAB_TOKEN"] = "fake-token"

    cfg = AppConfig(config_path=yaml_file)
    return cfg


def test_healing_result_model():
    result = HealingResult(
        pipeline_id="12345",
        job_name="build",
        status="resolved",
        elapsed_seconds=12.5,
    )
    assert result.status == "resolved"
    assert result.pipeline_id == "12345"
