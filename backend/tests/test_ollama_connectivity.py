"""
Comprehensive Tests for Environment-Aware Ollama Connectivity, Health Checks,
Authentication, Security, Timeouts, and Error Propagation.

Covers scenarios:
- Local and HTTPS production endpoint configuration
- Authenticated Ollama requests (OLLAMA_API_KEY Bearer token)
- Ollama server unreachable (503 offline)
- Incorrect / missing / non-downloaded model detection (exact tag & :latest)
- Health & inference request timeouts
- Network interruption
- Invalid authentication (401/403 from Ollama gateway)
- Zero leakage of internal URLs, API keys, or stack traces
"""

import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import app
import ollama_client

client = TestClient(app)


def _mock_response(status_code: int, json_data=None, text_data: str = ""):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.text = text_data
    resp.json.return_value = json_data if json_data is not None else {}
    return resp


def test_ollama_health_online_when_model_available(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:1b")

    mock_get = AsyncMock(
        return_value=_mock_response(200, {"models": [{"name": "llama3.2:1b"}, {"name": "llama3.2:latest"}]})
    )
    with patch("httpx.AsyncClient.get", mock_get):
        resp = client.get("/api/health/ollama")

    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "status": "online",
        "provider": "ollama",
        "model": "llama3.2:1b",
        "model_available": True,
    }


def test_ollama_health_model_matching_prevents_prefix_false_positive(monkeypatch):
    """Incorrect model 'llama3' must NOT match 'llama3.2:1b'."""
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3")

    mock_get = AsyncMock(
        return_value=_mock_response(200, {"models": [{"name": "llama3.2:1b"}]})
    )
    with patch("httpx.AsyncClient.get", mock_get):
        resp = client.get("/api/health/ollama")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "offline"
    assert body["model_available"] is False
    assert body["reason"] == "model_missing"
    assert body["message"] == "AI service temporarily unavailable"


def test_ollama_health_model_not_downloaded(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "mistral:7b")

    mock_get = AsyncMock(
        return_value=_mock_response(200, {"models": [{"name": "llama3.2:1b"}]})
    )
    with patch("httpx.AsyncClient.get", mock_get):
        resp = client.get("/api/health/ollama")

    assert resp.status_code == 503
    assert resp.json()["status"] == "offline"
    assert resp.json()["model_available"] is False


def test_ollama_health_server_unavailable(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://secret-tunnel.internal.example")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:1b")

    with patch("httpx.AsyncClient.get", AsyncMock(side_effect=httpx.ConnectError("Connection refused"))):
        resp = client.get("/api/health/ollama")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "offline"
    assert body["model_available"] is False
    assert body["message"] == "AI service temporarily unavailable"
    # Must never leak private endpoint URL
    assert "secret-tunnel" not in str(body)


def test_ollama_health_timeout(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://ollama.example.com")

    with patch("httpx.AsyncClient.get", AsyncMock(side_effect=httpx.ReadTimeout("timed out"))):
        resp = client.get("/api/health/ollama")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "offline"
    assert body["reason"] == "timeout"


def test_ollama_health_invalid_auth_no_secret_leak(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://ollama.example.com")
    monkeypatch.setenv("OLLAMA_API_KEY", "super-secret-token-xyz")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:1b")

    mock_get = AsyncMock(return_value=_mock_response(401, {"error": "Unauthorized"}))
    with patch("httpx.AsyncClient.get", mock_get):
        resp = client.get("/api/health/ollama")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "offline"
    assert body["reason"] == "auth_error"
    assert "super-secret-token-xyz" not in str(body)
    assert "ollama.example.com" not in str(body)

    # Confirm outbound request carried the Bearer token header
    sent_headers = mock_get.call_args.kwargs.get("headers", {})
    assert sent_headers.get("Authorization") == "Bearer super-secret-token-xyz"


def test_production_blocks_localhost_and_insecure_http(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ALLOW_LOCAL_OLLAMA_IN_PROD", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")

    resp = client.get("/api/health/ollama")
    assert resp.status_code == 503
    assert resp.json()["reason"] == "local_endpoint_in_production"

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://remote-vm.example.com:11434")
    resp2 = client.get("/api/health/ollama")
    assert resp2.status_code == 503
    assert resp2.json()["reason"] == "https_required"


def test_chat_handles_timeout_and_network_interruption(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://ollama.example.com")
    monkeypatch.setenv("OLLAMA_API_KEY", "secret-key-abc")

    # Timeout
    with patch("httpx.AsyncClient.post", AsyncMock(side_effect=httpx.ReadTimeout("Request timed out"))):
        resp = client.post("/api/chat", json={"message": "I have a mild tension headache"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is False
    assert data["reply"] == ""
    assert "timed out" in data["error"].lower()
    assert "secret-key-abc" not in data["error"]

    # Network interruption mid-flight
    with patch("httpx.AsyncClient.post", AsyncMock(side_effect=httpx.RemoteProtocolError("peer closed"))):
        resp2 = client.post("/api/chat", json={"message": "I feel slightly dizzy"})
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["success"] is False
    assert data2["reply"] == ""
    assert "communication failure" in data2["error"].lower()


def test_production_https_chat_inference_forwards_auth_and_returns_citations(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://ollama.example.com")
    monkeypatch.setenv("OLLAMA_API_KEY", "prod-bearer-secret")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:1b")

    mock_post = AsyncMock(
        return_value=_mock_response(
            200,
            {"response": "Tension headaches are often related to muscle strain or dehydration [1].", "eval_count": 42},
        )
    )
    with patch("httpx.AsyncClient.post", mock_post):
        resp = client.post("/api/chat", json={"message": "mild headache since morning"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert "Tension headaches" in data["reply"]
    assert len(data["citations"]) >= 1
    sent_headers = mock_post.call_args.kwargs.get("headers", {})
    assert sent_headers.get("Authorization") == "Bearer prod-bearer-secret"
