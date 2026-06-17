"""
Skill 3: FixGenerator — Generate code fixes based on failure analysis.
"""

from __future__ import annotations

import difflib
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from cicd_agent.llm.client import DashScopeClient
from cicd_agent.skills.log_analyzer import FailureAnalysis

logger = logging.getLogger(__name__)


class FixPatch(BaseModel):
    """Output from fix generation."""
    file_path: str
    original_content: str = ""
    fixed_content: str = ""
    diff: str = ""
    explanation: str = ""
    needs_human_review: bool = True
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    fix_type: str = ""  # dependency_update / api_adaptation / type_fix / config_fix / other


class FixGenerator:
    """Generates code patches to resolve CI build failures.

    Supports:
    - Dependency version updates (package.json, requirements.txt, go.mod, etc.)
    - API adaptation (breaking changes in library APIs)
    - Type corrections (TypeScript, Python type hints)
    - Configuration fixes (env vars, build config)
    """

    SYSTEM_PROMPT = """\
你是一名资深开发工程师，擅长修复 CI/CD 构建失败问题。

你的任务：根据失败分析和当前代码，生成修复后的完整文件内容。

要求：
1. 输出修复后的完整文件代码（不是 diff，是完整内容）
2. 保持代码风格与原文件一致
3. 仅修改导致失败的部分，不要做无关改动
4. 在修复代码最顶部或最底部添加注释说明修复原因

请先输出修复后的完整代码（用 ``` 代码块包裹），然后用 ---分隔--- 标记，
再输出 JSON 格式的解释：
{
  "explanation": "修复说明",
  "needs_human_review": true/false,
  "confidence": 0.0-1.0,
  "fix_type": "dependency_update|api_adaptation|type_fix|config_fix|other"
}
"""

    def __init__(self, llm: DashScopeClient):
        self.llm = llm

    def generate(
        self,
        failure: FailureAnalysis,
        repo_path: str | Path,
        file_path: str | None = None,
    ) -> FixPatch:
        """Generate a fix patch for the identified failure.

        Args:
            failure: Structured failure analysis from LogAnalyzer.
            repo_path: Root of the code repository.
            file_path: Relative path to the file to fix (from failure analysis if not given).

        Returns:
            FixPatch with original + fixed content and unified diff.
        """
        repo = Path(repo_path)
        target_file = file_path or failure.file_path

        if not target_file:
            return FixPatch(
                file_path="",
                explanation="No target file identified from failure analysis",
                needs_human_review=True,
                fix_type="other",
            )

        abs_path = repo / target_file
        if not abs_path.exists():
            return FixPatch(
                file_path=target_file,
                explanation=f"File not found in repository: {target_file}",
                needs_human_review=True,
                fix_type="other",
            )

        try:
            original_content = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return FixPatch(
                file_path=target_file,
                explanation=f"Failed to read file: {exc}",
                needs_human_review=True,
                fix_type="other",
            )

        # Truncate very large files
        content_for_llm = original_content
        truncated = False
        if len(content_for_llm) > 4000:
            content_for_llm = content_for_llm[:4000] + "\n... (truncated)"
            truncated = True

        prompt = f"""\
{self.SYSTEM_PROMPT}

## 失败分析
- 错误类型: {failure.failure_type}
- 错误位置: {failure.location}
- 错误摘要: {failure.error_summary}
- 根因分析: {failure.root_cause}
- 修复建议: {failure.suggestion}

## 文件信息
- 路径: {target_file}
- {"⚠️ 文件过长已截断" if truncated else "完整文件"}

=== 文件当前内容 ===
{content_for_llm}
"""
        try:
            raw = self.llm.predict(prompt)
            return self._parse_response(target_file, original_content, raw)
        except Exception as exc:
            logger.exception("Fix generation failed")
            return FixPatch(
                file_path=target_file,
                original_content=original_content,
                explanation=f"LLM fix generation failed: {exc}",
                needs_human_review=True,
                fix_type="other",
            )

    def _parse_response(self, file_path: str, original: str, raw: str) -> FixPatch:
        """Parse LLM response to extract code and metadata."""
        import re, json

        fixed_content = ""
        explanation = ""
        needs_human_review = True
        confidence = 0.5
        fix_type = "other"

        # Try to extract code block
        code_match = re.search(r"```(?:\w*)\s*\n(.*?)```", raw, re.DOTALL)
        if code_match:
            fixed_content = code_match.group(1).strip()

        # Try to extract JSON metadata after separator
        if "---分隔---" in raw:
            meta_part = raw.split("---分隔---", 1)[1]
        elif "---" in raw:
            meta_part = raw.rsplit("---", 1)[1]
        else:
            meta_part = raw

        try:
            meta = self.llm._extract_json(meta_part)
            explanation = meta.get("explanation", "")
            needs_human_review = meta.get("needs_human_review", True)
            confidence = meta.get("confidence", 0.5)
            fix_type = meta.get("fix_type", "other")
        except (ValueError, Exception):
            explanation = "Fix generated (metadata parsing failed, human review recommended)"

        # Generate unified diff
        diff_text = ""
        if fixed_content:
            diff_lines = list(difflib.unified_diff(
                original.splitlines(keepends=True),
                fixed_content.splitlines(keepends=True),
                fromfile=f"a/{file_path}",
                tofile=f"b/{file_path}",
            ))
            diff_text = "".join(diff_lines)

        return FixPatch(
            file_path=file_path,
            original_content=original,
            fixed_content=fixed_content,
            diff=diff_text,
            explanation=explanation,
            needs_human_review=needs_human_review,
            confidence=confidence,
            fix_type=fix_type,
        )

    def generate_dependency_fix(
        self,
        repo_path: str | Path,
        dependency_file: str,
        updates: list[dict[str, str]],
    ) -> FixPatch:
        """Generate a fix that updates dependency versions.

        Args:
            repo_path: Repository root.
            dependency_file: Name of the dependency file (e.g. "package.json").
            updates: List of dicts with keys: name, current_version, target_version.

        Returns:
            FixPatch with version updates applied.
        """
        repo = Path(repo_path)
        abs_path = repo / dependency_file

        if not abs_path.exists():
            return FixPatch(
                file_path=dependency_file,
                explanation=f"Dependency file not found: {dependency_file}",
                needs_human_review=True,
                fix_type="dependency_update",
            )

        original_content = abs_path.read_text(encoding="utf-8", errors="replace")

        updates_desc = "\n".join(
            f"- {u['name']}: {u.get('current_version', '?')} → {u['target_version']}"
            for u in updates
        )

        prompt = f"""\
请更新以下依赖配置文件中的版本号。

文件: {dependency_file}
需要更新的依赖:
{updates_desc}

要求：
1. 仅修改版本号，不要改变文件结构或格式
2. 输出修改后的完整文件内容（用 ``` 代码块包裹）
3. 用 ---分隔--- 标记后输出 JSON:
   {{"explanation": "...", "needs_human_review": true, "confidence": 0.8, "fix_type": "dependency_update"}}

=== 当前文件内容 ===
{original_content[:4000]}
"""
        try:
            raw = self.llm.predict(prompt)
            return self._parse_response(dependency_file, original_content, raw)
        except Exception as exc:
            logger.exception("Dependency fix generation failed")
            return FixPatch(
                file_path=dependency_file,
                original_content=original_content,
                explanation=f"Failed to generate dependency fix: {exc}",
                needs_human_review=True,
                fix_type="dependency_update",
            )
