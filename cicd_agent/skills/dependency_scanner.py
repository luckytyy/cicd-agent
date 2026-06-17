"""
Skill 2: DependencyScanner — Scan project dependencies for outdated versions and CVEs.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from cicd_agent.llm.client import DashScopeClient

logger = logging.getLogger(__name__)


class DependencyInfo(BaseModel):
    name: str
    current_version: str = ""
    latest_version: str = ""
    is_outdated: bool = False
    has_cve: bool = False
    cve_ids: list[str] = Field(default_factory=list)
    severity: str = ""  # low / medium / high / critical


class DependencyReport(BaseModel):
    """Output from dependency scanning."""
    package_file: str
    ecosystem: str  # npm / pip / go / maven
    total_dependencies: int = 0
    outdated_count: int = 0
    vulnerable_count: int = 0
    dependencies: list[DependencyInfo] = Field(default_factory=list)
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


# Mapping lock-file → ecosystem
_ECOSYSTEM_MAP: dict[str, str] = {
    "package.json": "npm",
    "package-lock.json": "npm",
    "yarn.lock": "npm",
    "requirements.txt": "pip",
    "Pipfile.lock": "pip",
    "poetry.lock": "pip",
    "pyproject.toml": "pip",
    "go.mod": "go",
    "go.sum": "go",
    "pom.xml": "maven",
    "build.gradle": "maven",
    "Gemfile.lock": "ruby",
}


class DependencyScanner:
    """Scans project dependency configuration files, identifies outdated
    versions and known security vulnerabilities.

    Supports: npm (package.json), pip (requirements.txt), Go (go.mod),
    Maven (pom.xml), and Ruby (Gemfile.lock).
    """

    SYSTEM_PROMPT = """\
你是一名资深依赖管理工程师。请分析以下依赖配置文件，返回结构化 JSON。

返回格式：
{
  "dependencies": [
    {
      "name": "包名",
      "current_version": "当前版本",
      "latest_version": "你了解的最新稳定版本（如不确定则留空）",
      "is_outdated": true/false,
      "has_cve": true/false,
      "cve_ids": ["CVE-xxxx-xxxx", ...],
      "severity": "low|medium|high|critical"
    }
  ],
  "summary": "整体评估",
  "recommendations": ["建议1", "建议2"]
}

注意：
- 仅标记你确信存在已知 CVE 的包
- is_outdated 的判断标准：当前版本落后最新版本 2 个以上主版本
"""

    SCAN_FILES = [
        "package.json", "package-lock.json",
        "requirements.txt", "Pipfile.lock", "pyproject.toml",
        "go.mod",
        "pom.xml", "build.gradle",
        "Gemfile.lock",
    ]

    def __init__(self, llm: DashScopeClient):
        self.llm = llm

    def scan(self, repo_path: str | Path) -> list[DependencyReport]:
        """Scan all supported dependency files in *repo_path*.

        Args:
            repo_path: Root path of the code repository.

        Returns:
            List of DependencyReport, one per detected dependency file.
        """
        repo = Path(repo_path)
        reports: list[DependencyReport] = []

        for filename in self.SCAN_FILES:
            filepath = repo / filename
            if not filepath.exists():
                continue

            logger.info("Scanning dependency file: %s", filepath)
            report = self._scan_file(filepath, filename)
            reports.append(report)

        if not reports:
            logger.warning("No supported dependency files found in %s", repo_path)

        return reports

    def _scan_file(self, filepath: Path, filename: str) -> DependencyReport:
        ecosystem = _ECOSYSTEM_MAP.get(filename, "unknown")
        try:
            content = filepath.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return DependencyReport(
                package_file=str(filepath),
                ecosystem=ecosystem,
                summary=f"Failed to read file: {exc}",
            )

        # Truncate very large files
        if len(content) > 6000:
            content = content[:6000] + "\n... (truncated)"

        prompt = f"""\
{self.SYSTEM_PROMPT}

文件类型: {filename}
生态: {ecosystem}

=== 文件内容 ===
{content}
"""
        try:
            data = self.llm.predict_json(prompt)
            deps = [DependencyInfo(**d) for d in data.get("dependencies", [])]
            return DependencyReport(
                package_file=filename,
                ecosystem=ecosystem,
                total_dependencies=len(deps),
                outdated_count=sum(1 for d in deps if d.is_outdated),
                vulnerable_count=sum(1 for d in deps if d.has_cve),
                dependencies=deps,
                summary=data.get("summary", ""),
                recommendations=data.get("recommendations", []),
            )
        except Exception as exc:
            logger.exception("Dependency scan failed for %s", filepath)
            return DependencyReport(
                package_file=filename,
                ecosystem=ecosystem,
                summary=f"Scan failed: {exc}",
            )

    def scan_single_file(self, filepath: str | Path) -> DependencyReport:
        """Scan a specific dependency file."""
        fp = Path(filepath)
        if not fp.exists():
            return DependencyReport(
                package_file=str(fp),
                ecosystem="unknown",
                summary=f"File not found: {fp}",
            )
        return self._scan_file(fp, fp.name)
