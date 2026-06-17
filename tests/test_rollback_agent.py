"""
Tests for RollbackAgent skill.
"""

import asyncio
from unittest.mock import AsyncMock, patch, MagicMock

import pytest

from cicd_agent.skills.rollback_agent import RollbackAgent, RollbackResult


@pytest.fixture
def agent():
    return RollbackAgent(
        prometheus_url="http://localhost:9090",
        error_rate_threshold=0.01,
        check_interval=1,
        monitor_duration=5,
    )


@pytest.mark.asyncio
async def test_query_error_rate_success(agent):
    """Test Prometheus query parsing."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"value": [1234567890, "0.005"]}],
        },
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as MockClient:
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = mock_client

        rate = await agent.query_error_rate()
        assert rate == 0.005


@pytest.mark.asyncio
async def test_query_error_rate_no_results(agent):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"status": "success", "data": {"result": []}}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as MockClient:
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = mock_client

        rate = await agent.query_error_rate()
        assert rate == 0.0


def test_rollback_result_model():
    result = RollbackResult(
        status="rolled_back",
        error_rate=0.05,
        threshold=0.01,
        reason="Error rate exceeded SLO",
        checks_performed=3,
    )
    assert result.status == "rolled_back"
    assert result.error_rate > result.threshold
