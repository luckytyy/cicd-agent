"""
Skill 1: LogAnalyzer — Parse CI/CD build logs and extract structured failure info.
"""

from __future__ import annotations

import logging
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from cicd_agent.llm.client import DashScopeClient

logger = logging.getLogger(__name__)


class FailureType(str, Enum):
    DEPENDENCY_ERROR = "dependency_error"
    CODE_ERROR = "code_error"
    TEST_FAILURE = "test_failure"
    ENV_ERROR = "env_error"
    UNKNOWN = "unknown"


class FailureAnalysis(BaseModel):
    """Structured output from log analysis."""

    failure_type: FailureType = FailureType.UNKNOWN
    location: str = ""
    file_path: str | None = None
    line_number: int | None = None
    error_summary: str = ""
    root_cause: str = ""
    suggestion: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    raw_snippet: str = ""

    class Config:
        use_enum_values = True


class LogAnalyzer:
    """Parses pipeline build logs and extracts structured failure information.

    Supports logs from GitLab CI, GitHub Actions, and Jenkins.
    For oversized logs, performs intelligent extraction of relevant sections
    around error keywords before passing to the LLM.
    """

    SYSTEM_PROMPT = """\
你是 CI/CD Pipeline 故障诊断专家。你的任务是分析构建日志，精确提取失败信息。

请严格按照以下 JSON Schema 返回结果（不要包含其他内容）：
{
  "failure_type": "dependency_error" | "code_error" | "test_failure" | "env_error" | "unknown",
  "location": "文件名:行号 或 stage名称/job名称",
  "file_path": "导致失败的文件相对路径（如可识别）",
  "line_number": 行号数字或null,
  "error_summary": "一句话描述错误",
  "root_cause": "根因分析（2-3句）",
  "suggestion": "建议的修复方式",
  "confidence": 0.0-1.0之间的置信度,
  "raw_snippet": "关键错误日志原文（最多500字符）"
}

判断规则：
- dependency_error: 依赖版本冲突、包不存在、npm/pip/go模块解析失败、类型定义缺失
- code_error: 编译错误、语法错误、类型错误、API调用不匹配
- test_failure: 单元测试或集成测试断言失败
- env_error: 网络超时、磁盘空间不足、环境变量缺失、权限不足、OOM
"""

    def __init__(self, llm: DashScopeClient, error_keywords: list[str] | None = None, max_log_chars: int = 8000):
        self.llm = llm
        self.max_log_chars = max_log_chars
        self.error_keywords = error_keywords or [
            "ERROR", "FAILED", "Traceback", "Exception", "FATAL",
            "panic", "cannot find", "not found", "EACCES", "OOMKilled",
        ]

    def _extract_relevant_section(self, log: str) -> str:
        """For large logs, extract the most relevant sections around error keywords."""
        if len(log) <= self.max_log_chars:
            return log

        lines = log.split("\n")
        relevant_indices: set[int] = set()

        for i, line in enumerate(lines):
            if any(kw in line for kw in self.error_keywords):
                # Include 5 lines before and 10 lines after the error line
                for j in range(max(0, i - 5), min(len(lines), i + 11)):
                    relevant_indices.add(j)

        if not relevant_indices:
            # Fallback: return the tail of the log
            return log[-self.max_log_chars:]

        relevant_lines = [lines[i] for i in sorted(relevant_indices)]
        result = "\n".join(relevant_lines)

        # Final truncation if still too long
        if len(result) > self.max_log_chars:
            result = result[-self.max_log_chars:]

        return result

    def analyze(self, log_content: str, pipeline_id: str = "", job_name: str = "") -> FailureAnalysis:
        """Analyze a build log and return structured failure info.

        Args:
            log_content: Raw log text from the CI system.
            pipeline_id: Pipeline identifier (for context).
            job_name: Job name within the pipeline.

        Returns:
            FailureAnalysis with structured error details.
        """
        if not log_content or not log_content.strip():
            return FailureAnalysis(
                failure_type=FailureType.UNKNOWN,
                error_summary="Empty log content provided",
                suggestion="Check if the CI job actually produced any output",
            )

        relevant_log = self._extract_relevant_section(log_content)
        logger.info(
            "Analyzing log for pipeline=%s job=%s (original=%d chars, relevant=%d chars)",
            pipeline_id, job_name, len(log_content), len(relevant_log),
        )

        prompt = f"""\
{self.SYSTEM_PROMPT}

Pipeline ID: {pipeline_id}
Job Name: {job_name}

=== 构建日志（已截取关键段） ===
{relevant_log}
"""

        try:
            data = self.llm.predict_json(prompt)
            return FailureAnalysis(**data)
        except Exception as exc:
            logger.exception("LLM log analysis failed")
            return FailureAnalysis(
                failure_type=FailureType.UNKNOWN,
                error_summary=f"Log analysis LLM call failed: {exc}",
                suggestion="Retry or escalate to human engineer",
                raw_snippet=log_content[-500:],
            )
