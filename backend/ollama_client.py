"""
Environment-Aware Ollama LLM Integration
Handles local development (http://127.0.0.1:11434) and production deployments
connecting to a secure HTTPS Ollama endpoint (Option A: authenticated self-hosted
tunnel/private network, Option B: cloud-hosted Ollama VM).

Security guarantees:
- All Ollama communication stays server-side inside FastAPI.
- Credentials (OLLAMA_API_KEY, tunnel tokens) and private URLs are never returned
  to the frontend or included in error payloads.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
import httpx


class OllamaUnavailableException(Exception):
    """Raised when the configured Ollama service is unreachable or misconfigured."""
    pass


_LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


def is_production_env() -> bool:
    env = (os.getenv("ENVIRONMENT") or os.getenv("APP_ENV") or "").strip().lower()
    return bool(os.getenv("VERCEL")) or env in {"prod", "production"}


def get_ollama_base_url() -> str:
    """
    Returns configured Ollama endpoint URL.
    Prefers OLLAMA_BASE_URL, falls back to OLLAMA_HOST, defaulting to local loopback.
    """
    raw = os.getenv("OLLAMA_BASE_URL") or os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434"
    return raw.strip().rstrip("/")


# Backwards-compatible alias for existing callers/tests
def get_ollama_host() -> str:
    return get_ollama_base_url()


def get_default_model() -> str:
    return (os.getenv("OLLAMA_MODEL") or "llama3.2:1b").strip()


def get_health_timeout() -> float:
    try:
        return max(1.0, float(os.getenv("OLLAMA_HEALTH_TIMEOUT", "5.0")))
    except ValueError:
        return 5.0


def get_request_timeout() -> float:
    try:
        return max(5.0, float(os.getenv("OLLAMA_REQUEST_TIMEOUT", "45.0")))
    except ValueError:
        return 45.0


def _validate_endpoint_security(base_url: str) -> Optional[str]:
    """
    Validates scheme and host rules:
    - Local loopback (127.0.0.1 / localhost / ::1) may use HTTP for local dev.
    - Remote endpoints in production must use HTTPS unless ALLOW_INSECURE_OLLAMA_HTTP=1.
    Returns an error reason string if invalid, otherwise None.
    """
    try:
        parsed = urlparse(base_url)
    except Exception:
        return "invalid_url"

    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "invalid_url"

    hostname = (parsed.hostname or "").lower()
    is_local = hostname in _LOCAL_HOSTNAMES

    if is_production_env() and is_local and not os.getenv("ALLOW_LOCAL_OLLAMA_IN_PROD"):
        return "local_endpoint_in_production"

    allow_insecure = os.getenv("ALLOW_INSECURE_OLLAMA_HTTP", "").lower() in {"1", "true", "yes"}
    if parsed.scheme != "https" and not is_local and not allow_insecure:
        return "https_required"

    return None


def _build_ollama_headers() -> Dict[str, str]:
    """
    Constructs outbound authentication headers for protected Option A tunnels
    or Option B cloud-hosted Ollama reverse proxies.
    """
    headers: Dict[str, str] = {"Accept": "application/json"}

    api_key = (os.getenv("OLLAMA_API_KEY") or "").strip()
    if api_key:
        header_name = (os.getenv("OLLAMA_AUTH_HEADER") or "Authorization").strip()
        auth_scheme = (os.getenv("OLLAMA_AUTH_SCHEME") or "Bearer").strip()
        if header_name.lower() == "authorization" and auth_scheme:
            headers[header_name] = f"{auth_scheme} {api_key}"
        else:
            headers[header_name] = api_key

    # Optional Cloudflare Access Service Token headers for Zero Trust tunnels
    cf_id = (os.getenv("CF_ACCESS_CLIENT_ID") or "").strip()
    cf_secret = (os.getenv("CF_ACCESS_CLIENT_SECRET") or "").strip()
    if cf_id and cf_secret:
        headers["CF-Access-Client-Id"] = cf_id
        headers["CF-Access-Client-Secret"] = cf_secret

    return headers


def _model_matches(configured: str, installed: str) -> bool:
    c = configured.strip().lower()
    i = installed.strip().lower()
    if not c or not i:
        return False
    if c == i:
        return True
    # Handle implicit ':latest' tag on either side (e.g. 'llama3.2' <-> 'llama3.2:latest')
    if ":" not in c and i == f"{c}:latest":
        return True
    if ":" not in i and c == f"{i}:latest":
        return True
    return False


async def check_ollama_health(model: Optional[str] = None) -> Dict[str, Any]:
    """
    Checks whether the configured Ollama endpoint is reachable AND the configured model exists.
    Never exposes private URLs, API keys, or stack traces.
    """
    base_url = get_ollama_base_url()
    target_model = (model or get_default_model()).strip()

    sec_issue = _validate_endpoint_security(base_url)
    if sec_issue is not None:
        return {
            "status": "offline",
            "provider": "ollama",
            "model": target_model,
            "model_available": False,
            "is_running": False,
            "configured_model": target_model,
            "available_models": [],
            "model_installed": False,
            "reason": sec_issue,
            "message": "AI service temporarily unavailable",
            "error": "Ollama endpoint is not configured for this environment.",
        }

    headers = _build_ollama_headers()
    timeout = get_health_timeout()

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{base_url}/api/tags", headers=headers)

        if resp.status_code in (401, 403):
            return {
                "status": "offline",
                "provider": "ollama",
                "model": target_model,
                "model_available": False,
                "is_running": False,
                "configured_model": target_model,
                "available_models": [],
                "model_installed": False,
                "reason": "auth_error",
                "message": "AI service temporarily unavailable",
                "error": "Authentication failed while contacting the Ollama service.",
            }

        if resp.status_code != 200:
            return {
                "status": "offline",
                "provider": "ollama",
                "model": target_model,
                "model_available": False,
                "is_running": False,
                "configured_model": target_model,
                "available_models": [],
                "model_installed": False,
                "reason": f"http_{resp.status_code}",
                "message": "AI service temporarily unavailable",
                "error": f"Ollama service returned HTTP {resp.status_code}.",
            }

        data = resp.json()
        models: List[str] = [
            str(m.get("name")) for m in data.get("models", []) if isinstance(m, dict) and m.get("name")
        ]
        model_available = any(_model_matches(target_model, m) for m in models)

        if not model_available:
            return {
                "status": "offline",
                "provider": "ollama",
                "model": target_model,
                "model_available": False,
                "is_running": False,
                "configured_model": target_model,
                "available_models": models,
                "model_installed": False,
                "reason": "model_missing",
                "message": "AI service temporarily unavailable",
                "error": f"Configured model '{target_model}' is not available on the Ollama server.",
            }

        return {
            "status": "online",
            "provider": "ollama",
            "model": target_model,
            "model_available": True,
            "is_running": True,
            "configured_model": target_model,
            "available_models": models,
            "model_installed": True,
        }

    except httpx.TimeoutException:
        return {
            "status": "offline",
            "provider": "ollama",
            "model": target_model,
            "model_available": False,
            "is_running": False,
            "configured_model": target_model,
            "available_models": [],
            "model_installed": False,
            "reason": "timeout",
            "message": "AI service temporarily unavailable",
            "error": "Timed out while checking the Ollama service.",
        }
    except httpx.ConnectError:
        return {
            "status": "offline",
            "provider": "ollama",
            "model": target_model,
            "model_available": False,
            "is_running": False,
            "configured_model": target_model,
            "available_models": [],
            "model_installed": False,
            "reason": "unreachable",
            "message": "AI service temporarily unavailable",
            "error": "Ollama server is not running or unreachable. Please verify the Ollama service is active.",
        }
    except Exception:
        return {
            "status": "offline",
            "provider": "ollama",
            "model": target_model,
            "model_available": False,
            "is_running": False,
            "configured_model": target_model,
            "available_models": [],
            "model_installed": False,
            "reason": "error",
            "message": "AI service temporarily unavailable",
            "error": "Unable to reach the Ollama service.",
        }


async def generate_response(
    prompt: str,
    system_prompt: str,
    model: Optional[str] = None,
    temperature: float = 0.2,
) -> Dict[str, Any]:
    """
    Calls the configured Ollama endpoint for text generation.
    Sanitizes error responses so private endpoints and secrets are never exposed.
    """
    base_url = get_ollama_base_url()
    target_model = (model or get_default_model()).strip()

    sec_issue = _validate_endpoint_security(base_url)
    if sec_issue is not None:
        return {
            "success": False,
            "response": "",
            "model": target_model,
            "reason": sec_issue,
            "error": "Ollama endpoint is not configured for production HTTPS inference.",
        }

    try:
        max_tokens = int(os.getenv("OLLAMA_MAX_TOKENS", "750"))
    except ValueError:
        max_tokens = 750

    payload = {
        "model": target_model,
        "prompt": prompt,
        "system": system_prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "top_p": 0.9,
            "num_predict": max_tokens,
        },
    }

    headers = {**_build_ollama_headers(), "Content-Type": "application/json"}
    timeout = get_request_timeout()

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{base_url}/api/generate", json=payload, headers=headers)

        if resp.status_code == 200:
            data = resp.json()
            return {
                "success": True,
                "response": data.get("response", "").strip(),
                "model": target_model,
                "error": None,
                "eval_count": data.get("eval_count"),
            }

        if resp.status_code in (401, 403):
            return {
                "success": False,
                "response": "",
                "model": target_model,
                "reason": "auth_error",
                "error": "Ollama gateway rejected authentication credentials.",
            }

        if resp.status_code == 404:
            return {
                "success": False,
                "response": "",
                "model": target_model,
                "reason": "model_missing",
                "error": f"Model '{target_model}' is not available on the Ollama server.",
            }

        return {
            "success": False,
            "response": "",
            "model": target_model,
            "reason": f"http_{resp.status_code}",
            "error": f"Ollama returned HTTP {resp.status_code}.",
        }
    except httpx.ConnectError:
        return {
            "success": False,
            "response": "",
            "model": target_model,
            "reason": "unreachable",
            "error": "Ollama server is not running or unreachable. Please verify the Ollama service is active.",
        }
    except httpx.TimeoutException:
        return {
            "success": False,
            "response": "",
            "model": target_model,
            "reason": "timeout",
            "error": f"Ollama inference timed out after {int(timeout)}s.",
        }
    except Exception:
        return {
            "success": False,
            "response": "",
            "model": target_model,
            "reason": "communication_failure",
            "error": "Ollama communication failure: unable to complete inference request.",
        }
