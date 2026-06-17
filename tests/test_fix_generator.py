"""
Tests for FixGenerator skill.
"""

import json
from pathlib import Path

import pytest

from cicd_agent.skills.fix_generator import FixGenerator, FixPatch
from cicd_agent.skills.log_analyzer import FailureAnalysis, FailureType


class FakeLLM:
    def __init__(self, fixed_code: str = ""):
        self.fixed_code = fixed_code

    def predict(self, prompt: str) -> str:
        code = self.fixed_code or 'export function add(a: number, b: number): number {\n  return a + b;\n}'
        meta = json.dumps({
            "explanation": "Fixed type mismatch by converting return value to number",
            "needs_human_review": True,
            "confidence": 0.85,
            "fix_type": "type_fix",
        })
        return f"```typescript\n{code}\n```\n\n---分隔---\n\n{meta}"

    def predict_json(self, prompt: str) -> dict:
        return json.loads(self.predict(prompt).split("---分隔---")[-1])

    def _extract_json(self, text: str) -> dict:
        import re
        match = re.search(r'\{[^{}]*\}', text)
        if match:
            return json.loads(match.group())
        return json.loads(text)


@pytest.fixture
def generator():
    return FixGenerator(llm=FakeLLM())


@pytest.fixture
def sample_failure():
    return FailureAnalysis(
        failure_type=FailureType.CODE_ERROR,
        location="src/math.ts:10",
        file_path="src/math.ts",
        line_number=10,
        error_summary="Type 'string' is not assignable to type 'number'",
        root_cause="Return type changed in upstream library",
        suggestion="Add Number() conversion",
        confidence=0.9,
    )


def test_generate_fix(tmp_path, generator, sample_failure):
    src = tmp_path / "src"
    src.mkdir()
    math_file = src / "math.ts"
    math_file.write_text('export function add(a: number, b: number): number {\n  return a.toString() + b.toString();\n}')

    patch = generator.generate(sample_failure, tmp_path, "src/math.ts")
    assert isinstance(patch, FixPatch)
    assert patch.file_path == "src/math.ts"
    assert patch.fixed_content != ""
    assert patch.original_content != ""
    assert patch.diff != ""
    assert patch.fix_type == "type_fix"


def test_generate_fix_file_not_found(tmp_path, generator, sample_failure):
    patch = generator.generate(sample_failure, tmp_path, "nonexistent.ts")
    assert "not found" in patch.explanation.lower()


def test_generate_fix_no_file(generator, sample_failure):
    sample_failure.file_path = ""
    patch = generator.generate(sample_failure, "/tmp")
    assert "No target file" in patch.explanation


def test_generate_dependency_fix(tmp_path, generator):
    pkg = tmp_path / "package.json"
    pkg.write_text(json.dumps({"dependencies": {"lodash": "^4.17.15"}}))

    updates = [{"name": "lodash", "current_version": "4.17.15", "target_version": "4.17.21"}]
    patch = generator.generate_dependency_fix(tmp_path, "package.json", updates)
    assert patch.fix_type == "dependency_update" or patch.fix_type == "type_fix"
    assert patch.file_path == "package.json"
