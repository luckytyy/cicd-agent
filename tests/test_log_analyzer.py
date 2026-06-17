"""
Tests for LogAnalyzer skill.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from cicd_agent.skills.log_analyzer import FailureAnalysis, FailureType, LogAnalyzer


class FakeLLM:
    """Mock LLM client that returns predefined JSON."""

    def __init__(self, response: dict | str = None):
        self.response = response or {
            "failure_type": "dependency_error",
            "location": "src/utils.ts:42",
            "file_path": "src/utils.ts",
            "line_number": 42,
            "error_summary": "Type 'string' is not assignable to type 'number'",
            "root_cause": "Library API changed in v3.0, return type is now string instead of number",
            "suggestion": "Update the type annotation or add a Number() conversion",
            "confidence": 0.92,
            "raw_snippet": "error TS2322: Type 'string' is not assignable to type 'number'.",
        }

    def predict(self, prompt: str) -> str:
        return json.dumps(self.response)

    def predict_json(self, prompt: str) -> dict:
        return self.response


@pytest.fixture
def analyzer():
    return LogAnalyzer(llm=FakeLLM(), max_log_chars=8000)


SAMPLE_LOG = """
[12:00:01] Starting build...
[12:00:05] Installing dependencies...
[12:00:30] Compiling TypeScript...
[12:00:45] src/utils.ts(42,5): error TS2322: Type 'string' is not assignable to type 'number'.
[12:00:45] FAILED: Build failed with 1 error
[12:00:46] Error: Process completed with exit code 1
"""


def test_analyze_returns_structured_result(analyzer):
    result = analyzer.analyze(SAMPLE_LOG, pipeline_id="12345", job_name="build")
    assert isinstance(result, FailureAnalysis)
    assert result.failure_type == "dependency_error"
    assert result.file_path == "src/utils.ts"
    assert result.line_number == 42
    assert result.confidence > 0.5


def test_analyze_empty_log():
    analyzer = LogAnalyzer(llm=FakeLLM())
    result = analyzer.analyze("", pipeline_id="1", job_name="test")
    assert result.failure_type == FailureType.UNKNOWN
    assert "Empty log" in result.error_summary


def test_extract_relevant_section_small_log(analyzer):
    short = "ERROR: something broke"
    assert analyzer._extract_relevant_section(short) == short


def test_extract_relevant_section_large_log(analyzer):
    lines = [f"line {i}: normal output" for i in range(500)]
    lines[250] = "ERROR: something catastrophic happened here"
    large_log = "\n".join(lines)

    relevant = analyzer._extract_relevant_section(large_log)
    assert "ERROR: something catastrophic" in relevant
    assert len(relevant) <= analyzer.max_log_chars


def test_analyze_env_error():
    env_response = {
        "failure_type": "env_error",
        "location": "deploy/stage-1",
        "file_path": "",
        "line_number": None,
        "error_summary": "Connection refused to registry.npmjs.org",
        "root_cause": "Network issue - cannot reach npm registry",
        "suggestion": "Check network configuration and proxy settings",
        "confidence": 0.88,
        "raw_snippet": "npm ERR! network request failed",
    }
    analyzer = LogAnalyzer(llm=FakeLLM(env_response))
    result = analyzer.analyze("npm ERR! network request failed", pipeline_id="1", job_name="install")
    assert result.failure_type == "env_error"


def test_analyze_llm_failure():
    """When the LLM itself fails, should return a graceful fallback."""

    class BrokenLLM:
        def predict(self, prompt):
            raise RuntimeError("LLM API timeout")

        def predict_json(self, prompt):
            raise RuntimeError("LLM API timeout")

    analyzer = LogAnalyzer(llm=BrokenLLM())
    result = analyzer.analyze("some log content", pipeline_id="1", job_name="build")
    assert result.failure_type == FailureType.UNKNOWN
    assert "LLM call failed" in result.error_summary
