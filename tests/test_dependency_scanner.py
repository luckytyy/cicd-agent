"""
Tests for DependencyScanner skill.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cicd_agent.skills.dependency_scanner import DependencyScanner, DependencyReport, DependencyInfo


class FakeLLM:
    def __init__(self):
        self.call_count = 0

    def predict(self, prompt: str) -> str:
        self.call_count += 1
        return json.dumps(self.predict_json(prompt))

    def predict_json(self, prompt: str) -> dict:
        return {
            "dependencies": [
                {
                    "name": "express",
                    "current_version": "4.17.1",
                    "latest_version": "4.19.2",
                    "is_outdated": True,
                    "has_cve": False,
                    "cve_ids": [],
                    "severity": "",
                },
                {
                    "name": "lodash",
                    "current_version": "4.17.15",
                    "latest_version": "4.17.21",
                    "is_outdated": False,
                    "has_cve": True,
                    "cve_ids": ["CVE-2021-23337"],
                    "severity": "high",
                },
            ],
            "summary": "1 outdated dependency, 1 with known CVE",
            "recommendations": [
                "Update lodash to 4.17.21 to fix CVE-2021-23337",
                "Consider updating express to latest 4.x",
            ],
        }


@pytest.fixture
def scanner():
    return DependencyScanner(llm=FakeLLM())


def test_scan_package_json(tmp_path, scanner):
    pkg = tmp_path / "package.json"
    pkg.write_text(json.dumps({
        "dependencies": {"express": "^4.17.1", "lodash": "^4.17.15"},
    }))

    reports = scanner.scan(tmp_path)
    assert len(reports) == 1
    r = reports[0]
    assert r.package_file == "package.json"
    assert r.ecosystem == "npm"
    assert r.total_dependencies == 2
    assert r.vulnerable_count == 1
    assert any(d.name == "lodash" and d.has_cve for d in r.dependencies)


def test_scan_requirements_txt(tmp_path, scanner):
    req = tmp_path / "requirements.txt"
    req.write_text("flask==2.0.1\nrequests==2.26.0\n")

    reports = scanner.scan(tmp_path)
    assert len(reports) == 1
    assert reports[0].ecosystem == "pip"


def test_scan_empty_repo(tmp_path, scanner):
    reports = scanner.scan(tmp_path)
    assert len(reports) == 0


def test_scan_multiple_files(tmp_path, scanner):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "requirements.txt").write_text("flask==2.0.1")

    reports = scanner.scan(tmp_path)
    assert len(reports) == 2
    ecosystems = {r.ecosystem for r in reports}
    assert "npm" in ecosystems
    assert "pip" in ecosystems


def test_scan_single_file(tmp_path, scanner):
    go_mod = tmp_path / "go.mod"
    go_mod.write_text("module example.com/foo\ngo 1.19\nrequire github.com/gin-gonic/gin v1.8.1\n")

    report = scanner.scan_single_file(go_mod)
    assert report.ecosystem == "go"
    assert report.total_dependencies > 0
