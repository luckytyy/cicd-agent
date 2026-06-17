"""
Tests for PRManager skill.
"""

from unittest.mock import MagicMock, patch

import pytest

from cicd_agent.skills.pr_manager import MRResult, PRManager


def test_save_locally_fallback():
    """When GitLab is unreachable, should save patch locally."""
    manager = PRManager(
        gitlab_url="https://gitlab.invalid.example.com",
        gitlab_token="fake-token",
    )

    result = manager._save_locally(
        branch_name="auto-fix/test-123",
        fix_content="console.log('fixed');",
        file_path="src/index.ts",
        failure_type="code_error",
        error="Connection refused",
    )

    assert result.success is False
    assert result.degraded is True
    assert "Connection refused" in result.error


def test_build_mr_body():
    manager = PRManager(gitlab_url="https://gitlab.example.com", gitlab_token="fake")
    body = manager._build_mr_body(
        failure_type="dependency_error",
        error_summary="Outdated lodash version with CVE",
        suggestion="Update lodash to 4.17.21",
        diff="--- a/package.json\n+++ b/package.json\n-  \"lodash\": \"^4.17.15\"\n+  \"lodash\": \"^4.17.21\"",
    )
    assert "dependency_error" in body
    assert "CVE" in body
    assert "```diff" in body


def test_mr_result_model():
    result = MRResult(success=True, mr_url="https://gitlab.com/mr/1", mr_iid=1, branch_name="fix-123")
    assert result.success is True
    assert result.mr_iid == 1
