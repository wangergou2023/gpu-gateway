"""反向代理：HTTP 流式 + WebSocket + 租约门控。"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from aiohttp import web

HOP_REQUEST = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
}

HOP_RESPONSE = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "content-length",
}

WS_SKIP = {
    "host",
    "connection",
    "upgrade",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-protocol",
}


def is_heavy(service: dict[str, Any], method: str, path: str) -> bool:
    if service["adapter"] == "ollama":
        if path.startswith(("/api/generate", "/api/chat", "/api/embed", "/api/embeddings")):
            return True
        return path.startswith("/v1/")
    if service["adapter"] == "comfyui":
        return method.upper() == "POST" and path in ("/prompt", "/api/prompt")
    if service["adapter"] == "strata":
        if method.upper() != "POST":
            return False
        return path in (
            "/completion",
            "/v1/chat/completions",
            "/v1/completions",
            "/v1/messages",
            "/v1/responses",
            "/v1/images/generations",
        )
    return False


def client_ip(request: web.Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote or "unknown"


def _request_headers(request: web.Request) -> dict[str, str]:
    out = {}
    for key, value in request.headers.items():
        if key.lower() in HOP_REQUEST:
            continue
        out[key] = value
    forwarded = request.headers.get("X-Forwarded-For")
    client = request.remote or ""
    out["X-Forwarded-For"] = f"{forwarded}, {client}" if forwarded else client
    out["X-Forwarded-Host"] = request.host
    out["X-Forwarded-Proto"] = request.scheme
    # ComfyUI 的 Origin 校验只在 Host 为回环地址时触发；保留原始 Host 才能匹配浏览器的 Origin
    out["Host"] = request.host
    out["Accept-Encoding"] = "identity"
    return out


def _response_headers(headers: Any) -> dict[str, str]:
    out = {}
    for key, value in headers.items():
        if key.lower() in HOP_RESPONSE:
            continue
        out[key] = value
    return out


async def _body(request: web.Request):
    async for chunk in request.content.iter_chunked(65536):
        yield chunk


def make_proxy_app(runtime: Any, sid: str) -> web.Application:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", lambda request: proxy_request(runtime, sid, request))
    return app


async def proxy_request(runtime: Any, sid: str, request: web.Request) -> web.StreamResponse:
    service = runtime.store.service(sid)
    if not service:
        return web.json_response({"error": "unknown service"}, status=404)

    url = service["backend"].rstrip("/") + request.path_qs
    heavy = is_heavy(service, request.method, request.path)
    acquired = False

    if heavy:
        timeout = float(runtime.store.data["lease"]["maxWaitSec"])
        ok = await runtime.lease.acquire(sid, client_ip(request), timeout)
        if not ok:
            return web.json_response(
                {"error": "GPU 正被占用，请稍后重试"},
                status=503,
                headers={"Retry-After": "30"},
            )
        runtime.lease.begin(sid)
        if service["adapter"] == "comfyui":
            runtime.note_activity(sid, 2.0)
        acquired = True

    try:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await _ws_proxy(runtime, sid, request, url)
        return await _http_proxy(runtime, sid, request, url, heavy)
    finally:
        if acquired:
            await runtime.lease.end(sid)


async def _http_proxy(
    runtime: Any, sid: str, request: web.Request, url: str, heavy: bool
) -> web.StreamResponse:
    headers = _request_headers(request)
    data = _body(request) if request.can_read_body else None
    closer = None
    response: web.StreamResponse | None = None

    try:
        async with runtime.session.request(
            request.method,
            url,
            headers=headers,
            data=data,
            allow_redirects=False,
        ) as upstream:
            if heavy:
                closer = upstream.close
                runtime.lease.register_stream(sid, closer)

            response = web.StreamResponse(
                status=upstream.status,
                reason=upstream.reason,
                headers=_response_headers(upstream.headers),
            )
            await response.prepare(request)
            if request.method != "HEAD" and upstream.status not in (204, 304):
                async for chunk in upstream.content.iter_chunked(65536):
                    await response.write(chunk)
            await response.write_eof()
            return response
    except asyncio.CancelledError:
        raise
    except (ConnectionResetError, aiohttp.ClientError) as exc:
        runtime.log("WARN", sid, f"代理连接中断: {exc!r}")
        if response is None:
            return web.json_response({"error": "upstream error"}, status=502)
        return response
    finally:
        if closer is not None:
            runtime.lease.unregister_stream(sid, closer)


async def _ws_proxy(
    runtime: Any, sid: str, request: web.Request, url: str
) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    headers = {
        key: value for key, value in request.headers.items() if key.lower() not in WS_SKIP
    }
    headers["Host"] = request.host
    headers["X-Forwarded-Host"] = request.host
    headers["X-Forwarded-Proto"] = request.scheme

    try:
        async with runtime.session.ws_connect(url, headers=headers, heartbeat=30) as upstream:

            async def client_to_upstream() -> None:
                async for message in ws:
                    if message.type == web.WSMsgType.TEXT:
                        await upstream.send_str(message.data)
                    elif message.type == web.WSMsgType.BINARY:
                        await upstream.send_bytes(message.data)

            async def upstream_to_client() -> None:
                async for message in upstream:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        await ws.send_str(message.data)
                    elif message.type == aiohttp.WSMsgType.BINARY:
                        await ws.send_bytes(message.data)

            tasks = [
                asyncio.create_task(client_to_upstream()),
                asyncio.create_task(upstream_to_client()),
            ]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        runtime.log("WARN", sid, f"WebSocket 代理结束: {exc!r}")
    finally:
        await ws.close()
    return ws
