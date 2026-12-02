"""Authenticated local reverse proxy for Option A self-hosted Ollama tunnels.

Keeps Ollama bound to 127.0.0.1:11434 and exposes an authenticated HTTP listener
on 127.0.0.1:11435 for a secure tunnel (e.g., Cloudflare Tunnel). Every request
must present a matching `Authorization: Bearer <OLLAMA_API_KEY>` header, and only
read/inference routes are permitted.
"""

from __future__ import annotations

import hmac
import os
import sys

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

UPSTREAM_URL = (os.getenv("OLLAMA_UPSTREAM_URL") or "http://127.0.0.1:11434").strip().rstrip("/")
PROXY_HOST = (os.getenv("OLLAMA_PROXY_HOST") or "127.0.0.1").strip()
PROXY_PORT = int(os.getenv("OLLAMA_PROXY_PORT") or "11435")
PROXY_TIMEOUT = float(os.getenv("OLLAMA_PROXY_TIMEOUT") or "120.0")
ALLOWED_PATHS = {"/api/tags", "/api/generate", "/api/chat", "/api/version", "/api/show"}


def _get_required_api_key() -> str:
    key = (os.getenv("OLLAMA_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("OLLAMA_API_KEY must be set before starting ollama_auth_proxy")
    return key


app = FastAPI(title="HealthVault Ollama Auth Proxy", docs_url=None, redoc_url=None, openapi_url=None)


def _authorize(request: Request) -> None:
    expected = _get_required_api_key()
    auth = (request.headers.get("authorization") or "").strip()
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    provided = auth[7:].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.api_route("/{path:path}", methods=["GET", "POST", "HEAD"])
async def proxy_ollama(path: str, request: Request) -> Response:
    _authorize(request)

    normalized = f"/{path.lstrip('/')}"
    if normalized not in ALLOWED_PATHS:
        raise HTTPException(status_code=403, detail="Endpoint not permitted")

    body = await request.body()
    forward_headers = {}
    content_type = request.headers.get("content-type")
    if content_type:
        forward_headers["Content-Type"] = content_type
    accept = request.headers.get("accept")
    if accept:
        forward_headers["Accept"] = accept

    target_url = f"{UPSTREAM_URL}{normalized}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

    client = httpx.AsyncClient(timeout=PROXY_TIMEOUT)
    try:
        upstream_req = client.build_request(
            method=request.method,
            url=target_url,
            headers=forward_headers,
            content=body,
        )
        upstream_resp = await client.send(upstream_req, stream=True)
    except httpx.ConnectError:
        await client.aclose()
        raise HTTPException(status_code=503, detail="Upstream Ollama unreachable")
    except httpx.TimeoutException:
        await client.aclose()
        raise HTTPException(status_code=504, detail="Upstream Ollama timed out")

    resp_headers = {}
    if "content-type" in upstream_resp.headers:
        resp_headers["Content-Type"] = upstream_resp.headers["content-type"]

    async def _stream_body():
        try:
            async for chunk in upstream_resp.aiter_bytes():
                yield chunk
        finally:
            await upstream_resp.aclose()
            await client.aclose()

    return StreamingResponse(
        _stream_body(),
        status_code=upstream_resp.status_code,
        headers=resp_headers,
    )


if __name__ == "__main__":
    try:
        _get_required_api_key()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    uvicorn.run(
        app,
        host=PROXY_HOST,
        port=PROXY_PORT,
        log_level="warning",
        access_log=False,
    )
