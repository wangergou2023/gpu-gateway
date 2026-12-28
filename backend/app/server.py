"""HTTP 服务：管理 API + 静态 UI + 代理监听。"""

from __future__ import annotations

import asyncio
import pathlib
import sys
from typing import Any

from aiohttp import web

from .config import ConfigError, ConfigStore
from .proxy import make_proxy_app
from .runtime import Runtime


class ProxyHost:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.items: dict[str, dict[str, Any]] = {}

    async def apply(self) -> None:
        cfg = self.runtime.store.data
        wanted = {
            service["id"]: (service["listen"]["host"], int(service["listen"]["port"]))
            for service in cfg["services"]
            if service.get("enabled", True)
        }

        for sid, item in list(self.items.items()):
            if wanted.get(sid) != item["addr"]:
                await self._stop(sid)

        for sid, addr in wanted.items():
            if sid in self.items:
                continue
            service = self.runtime.store.service(sid) or {}
            app = make_proxy_app(self.runtime, sid)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, addr[0], addr[1])
            try:
                await site.start()
            except OSError as exc:
                await runner.cleanup()
                self.runtime.log("ERROR", sid, f"代理监听 {addr[0]}:{addr[1]} 失败: {exc}")
                continue
            self.items[sid] = {"addr": addr, "site": site, "runner": runner}
            self.runtime.log(
                "INFO",
                sid,
                f"代理监听 {addr[0]}:{addr[1]} → {service.get('backend')}",
            )

    async def _stop(self, sid: str) -> None:
        item = self.items.pop(sid, None)
        if not item:
            return
        try:
            await item["site"].stop()
            await item["runner"].cleanup()
        except Exception as exc:  # noqa: BLE001
            self.runtime.log("WARN", sid, f"停止代理失败: {exc!r}")

    async def stop(self) -> None:
        for sid in list(self.items):
            await self._stop(sid)


def make_api_app(runtime: Runtime) -> web.Application:
    app = web.Application()

    async def state(_: web.Request) -> web.Response:
        return web.json_response(runtime.state())

    async def get_config(_: web.Request) -> web.Response:
        return web.json_response(runtime.store.data)

    async def put_config(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "请求体不是合法 JSON"}, status=400)
        try:
            saved = await runtime.save_config(data)
        except ConfigError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            return web.json_response({"error": f"写入失败: {exc}"}, status=500)
        return web.json_response(saved)

    async def test_service(request: web.Request) -> web.Response:
        return web.json_response(await runtime.test_service(request.match_info["sid"]))

    async def start_service(request: web.Request) -> web.Response:
        return web.json_response(await runtime.start_service(request.match_info["sid"]))

    async def preview(request: web.Request) -> web.Response:
        return web.json_response(runtime.preview_release(request.match_info["sid"]))

    async def release(request: web.Request) -> web.Response:
        raw = request.query.get("force")
        force = True if raw == "1" else False if raw == "0" else None
        result = await runtime.lease.release_now(request.match_info["sid"], force=force)
        return web.json_response(result)

    async def switch(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "请求体不是合法 JSON"}, status=400)
        target = body.get("target")
        if not target:
            return web.json_response({"error": "缺少 target"}, status=400)
        started = asyncio.get_event_loop().time()
        ok = await runtime.lease.switch_to(target)
        duration_ms = int((asyncio.get_event_loop().time() - started) * 1000)
        return web.json_response({"ok": ok, "durationMs": duration_ms})

    async def logs(_: web.Request) -> web.Response:
        return web.json_response(runtime.events.snapshot())

    app.router.add_get("/api/state", state)
    app.router.add_get("/api/config", get_config)
    app.router.add_put("/api/config", put_config)
    app.router.add_post("/api/services/{sid}/test", test_service)
    app.router.add_post("/api/services/{sid}/start", start_service)
    app.router.add_post("/api/services/{sid}/release/preview", preview)
    app.router.add_post("/api/services/{sid}/release", release)
    app.router.add_post("/api/lease/switch", switch)
    app.router.add_get("/api/logs", logs)
    return app


def make_ui_app(runtime: Runtime, dist: pathlib.Path) -> web.Application:
    app = make_api_app(runtime)
    index = dist / "index.html"
    assets_dir = dist / "assets"

    def file_response(path: pathlib.Path, cache: str) -> web.StreamResponse:
        response = web.FileResponse(path)
        response.headers["Cache-Control"] = cache
        return response

    async def assets(request: web.Request) -> web.StreamResponse:
        """静态资源每次请求都从磁盘取。

        这样前端构建完刷新页面就生效，不需要重启进程。之前是启动时按「目录是否存在」
        决定要不要注册路由，于是「构建了但没重启」时 /assets/*.js 会掉进 SPA 兜底、
        返回 200 + text/html，浏览器直接白屏，而状态码看起来一切正常。
        """
        try:
            candidate = (assets_dir / request.match_info["path"]).resolve()
            inside = candidate.is_relative_to(assets_dir.resolve())
        except (OSError, ValueError):
            inside, candidate = False, None
        if not inside or candidate is None or not candidate.is_file():
            raise web.HTTPNotFound()  # 缺资源就老老实实 404，别回退成 index.html
        return file_response(candidate, "public, max-age=31536000, immutable")

    async def spa(request: web.Request) -> web.StreamResponse:
        if request.path.startswith("/api/"):
            return web.json_response({"error": "not found"}, status=404)
        if not index.exists():
            return web.Response(
                text="frontend/dist 不存在，请先执行：cd frontend && VITE_API_MODE=http npm run build",
                status=503,
            )
        tail = request.match_info.get("tail", "")
        # dist 根目录下的真实文件（favicon、robots 等）直接发；带扩展名却不存在的返 404
        if tail and "." in tail.rsplit("/", 1)[-1]:
            try:
                candidate = (dist / tail).resolve()
                inside = candidate.is_relative_to(dist.resolve())
            except (OSError, ValueError):
                inside, candidate = False, None
            if inside and candidate is not None and candidate.is_file():
                return file_response(candidate, "no-store")
            raise web.HTTPNotFound()
        return file_response(index, "no-store")

    app.router.add_get("/assets/{path:.*}", assets)
    app.router.add_get("/{tail:.*}", spa)
    return app


def default_dist_dir() -> pathlib.Path:
    """前端构建产物的默认位置；PyInstaller 打包后从解包目录读取。"""
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        return pathlib.Path(bundle_dir) / "frontend" / "dist"
    return pathlib.Path(__file__).resolve().parents[2] / "frontend" / "dist"


async def serve(
    config_path: str | pathlib.Path | None = None,
    dist: pathlib.Path | None = None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """启动网关，直到 stop_event 被置位（未传入时永远运行）。

    桌面版和 run.py 共用这里：桌面版在后台线程里传入自己的 stop_event，
    关闭窗口时触发它，从而让代理、管理界面和轮询任务都走正常清理流程。
    """
    store = ConfigStore(config_path)
    runtime = Runtime(store)
    ui_runner: web.AppRunner | None = None
    proxies: ProxyHost | None = None
    try:
        await runtime.start()

        ui_app = make_ui_app(runtime, dist or default_dist_dir())
        ui_runner = web.AppRunner(ui_app)
        await ui_runner.setup()
        ui_cfg = store.data["ui"]
        ui_site = web.TCPSite(ui_runner, ui_cfg["host"], int(ui_cfg["port"]))
        await ui_site.start()
        runtime.log("INFO", "gateway", f"管理界面 http://{ui_cfg['host']}:{ui_cfg['port']}")

        proxies = ProxyHost(runtime)
        runtime.on_config_applied = proxies.apply
        await proxies.apply()

        if stop_event is None:
            stop_event = asyncio.Event()
        await stop_event.wait()
    finally:
        if proxies is not None:
            await proxies.stop()
        if ui_runner is not None:
            await ui_runner.cleanup()
        await runtime.stop()
