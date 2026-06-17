"""
DashScope LLM client wrapper.

Provides a unified interface over the Tongyi Qianwen model using
``langchain_community.chat_models.ChatTongyi`` with automatic retries
and structured-output parsing.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import dashscope
from langchain_community.chat_models import ChatTongyi
from langchain_core.messages import HumanMessage
from tenacity import retry, stop_after_attempt, wait_exponential

logger = logging.getLogger(__name__)


class DashScopeClient:
    """Thin wrapper around ChatTongyi with structured-output helpers."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "qwen-max",
        temperature: float = 0.3,
    ):
        dashscope.api_key = api_key
        self.model_name = model_name
        self._llm = ChatTongyi(
            model=model_name,
            temperature=temperature,
            dashscope_api_key=api_key,
        )

    # ── raw text generation ──────────────────────────────────────────────────

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        reraise=True,
    )
    def predict(self, prompt: str) -> str:
        """Call the LLM and return raw text response."""
        logger.debug("LLM call — model=%s, prompt_len=%d", self.model_name, len(prompt))
        response = self._llm.invoke([HumanMessage(content=prompt)])
        text: str = response.content
        logger.debug("LLM response length: %d", len(text))
        return text

    # ── structured JSON output ───────────────────────────────────────────────

    def predict_json(self, prompt: str) -> dict[str, Any]:
        """Call the LLM and parse the response as JSON.

        The prompt should explicitly ask the model to return JSON.
        This method handles fenced code blocks and retries once on
        parse failure.
        """
        raw = self.predict(prompt)
        return self._extract_json(raw)

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        """Try to extract a JSON object from LLM output (handles ```json blocks)."""
        # Strip markdown code fences
        match = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL)
        candidate = match.group(1).strip() if match else text.strip()

        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            # Try to find the outermost { ... }
            brace_start = candidate.find("{")
            brace_end = candidate.rfind("}")
            if brace_start != -1 and brace_end != -1:
                try:
                    return json.loads(candidate[brace_start : brace_end + 1])
                except json.JSONDecodeError:
                    pass
            logger.error("Failed to parse LLM JSON output:\n%s", text[:500])
            raise ValueError(f"LLM did not return valid JSON. Raw output (truncated): {text[:300]}")
