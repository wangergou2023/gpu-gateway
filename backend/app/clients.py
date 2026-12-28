"""与 Ollama / ComfyUI / Strata 交互的客户端。"""

from __future__ import annotations

import asyncio
import json
import locale
import os
import subprocess
import sys
import time
from typing import Any

import aiohttp

IS_WIN = sys.platform == "win32"


def _decode_output(raw: bytes) -> str:
    """Windows 的 cmd 输出是本地代码页（中文系统为 GBK），Linux 是 UTF-8。"""
    for encoding in ("utf-8", locale.getpreferredencoding(False) or "utf-8"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


class BackendError(RuntimeError):
    pass


class BackendClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    # ---------------------------------------------------------------- generic
    async def get(
        self, url: str, timeout: float = 5.0, headers: dict[str, str] | None = None
    ) -> tuple[int, bytes, float]:
        t0 = time.perf_counter()
        async with self.session.get(
            url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)
        ) as response:
            body = await response.read()
            return response.status, body, (time.perf_counter() - t0) * 1000

    async def post(
        self,
        url: str,
        payload: dict[str, Any],
        timeout: float = 30.0,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        async with self.session.post(
            url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)
        ) as response:
            raw = await response.read()
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = raw.decode(errors="ignore")
            return response.status, body

    def _url(self, service: dict[str, Any], path: str) -> str:
        return service["backend"].rstrip("/") + path

    # ---------------------------------------------------------------- health
    async def health(self, service: dict[str, Any]) -> tuple[bool, int, bytes]:
        try:
            status, body, latency = await self.get(
                self._url(service, service["health"]["path"]), timeout=3.0
            )
            return 200 <= status < 400, int(latency), body
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return False, 0, b""

    # ---------------------------------------------------------------- state
    async def ollama_ps(self, service: dict[str, Any]) -> list[dict[str, Any]]:
        status, body, _ = await self.get(self._url(service, "/api/ps"))
        if status != 200:
            raise BackendError(f"/api/ps -> {status}")
        data = json.loads(body)
        return data.get("models", [])

    async def comfy_queue(self, service: dict[str, Any]) -> dict[str, Any]:
        status, body, _ = await self.get(self._url(service, "/queue"))
        if status != 200:
            raise BackendError(f"/queue -> {status}")
        data = json.loads(body)
        return {
            "running": len(data.get("queue_running", [])),
            "pending": len(data.get("queue_pending", [])),
        }

    # ---------------------------------------------------------------- release
    async def unload_ollama(self, service: dict[str, Any]) -> int:
        models = await self.ollama_ps(service)
        for model in models:
            await self.post(
                self._url(service, "/api/generate"),
                {"model": model["name"], "keep_alive": 0},
                timeout=10.0,
            )
        return len(models)

    async def free_comfy(self, service: dict[str, Any]) -> None:
        await self.post(
            self._url(service, "/free"),
            {"unload_models": True, "free_memory": True},
            timeout=10.0,
        )

    async def interrupt_comfy(self, service: dict[str, Any]) -> None:
        await self.post(self._url(service, "/interrupt"), {}, timeout=10.0)

    async def clear_comfy(self, service: dict[str, Any]) -> None:
        await self.post(self._url(service, "/queue"), {"clear": True}, timeout=10.0)

    # ---------------------------------------------------------------- strata
    @staticmethod
    def _strata_headers(service: dict[str, Any]) -> dict[str, str]:
        """Strata 管理接口（/v1/status、/unload）的鉴权头。

        优先用服务配置里的 strata.apiKey，留空则回退到环境变量 STRATA_API_KEY；
        两者都没有时仍尝试无鉴权访问（Strata 未启用 API Key 时可用）。
        """
        section = service.get("strata")
        if not isinstance(section, dict):
            section = {}
        key = str(section.get("apiKey") or os.environ.get("STRATA_API_KEY") or "").strip()
        return {"Authorization": f"Bearer {key}"} if key else {}

    async def strata_status(self, service: dict[str, Any]) -> dict[str, Any]:
        """读取 Strata 运行状态：模型是否已加载、在途请求数、引擎版本。"""
        headers = self._strata_headers(service)
        status, body, _ = await self.get(
            self._url(service, "/v1/status"), timeout=3.0, headers=headers
        )
        if status in (401, 403):
            raise BackendError(f"Strata 状态接口返回 {status}，请检查 API Key")
        if status == 404:
            return await self._strata_legacy_status(service, headers)
        if status != 200:
            raise BackendError(f"/v1/status -> {status}")
        data = json.loads(body)
        activity = data.get("activity") or {}
        try:
            in_flight = max(0, int(activity.get("in_flight") or 0))
        except (TypeError, ValueError):
            in_flight = 0
        return {
            "loaded": data.get("loaded"),
            "model": data.get("model"),
            "engine": data.get("engine"),
            "inFlight": in_flight,
            "pending": 0,
        }

    async def _strata_legacy_status(
        self, service: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        """旧版 Strata 没有 /v1/status 时退回 /status 的 busy/queued。"""
        status, body, _ = await self.get(
            self._url(service, "/status"), timeout=3.0, headers=headers
        )
        if status in (401, 403):
            raise BackendError(f"Strata 状态接口返回 {status}，请检查 API Key")
        if status != 200:
            raise BackendError(f"/status -> {status}")
        data = json.loads(body)
        try:
            queued = max(0, int(data.get("queued") or 0))
        except (TypeError, ValueError):
            queued = 0
        busy = bool(data.get("busy"))
        return {
            "loaded": None,
            "model": None,
            "engine": None,
            "inFlight": (1 if busy else 0) + queued,
            "pending": queued,
        }

    async def unload_strata(self, service: dict[str, Any], wait_s: float = 0.0) -> str:
        """调用 POST /unload 卸载模型并归还显存；wait_s 让服务器等待在途请求结束。"""
        path = "/unload"
        if wait_s and wait_s > 0:
            path += f"?wait={wait_s:g}"
        status, body = await self.post(
            self._url(service, path),
            {},
            timeout=max(15.0, wait_s + 10.0),
            headers=self._strata_headers(service),
        )
        if status in (401, 403):
            raise BackendError(f"/unload -> {status}，请检查 Strata API Key")
        if status == 409:
            raise BackendError("Strata 仍在生成或排队，无法卸载")
        if status != 200:
            raise BackendError(f"/unload -> {status}")
        if isinstance(body, dict):
            return str(body.get("status") or "ok")
        return "ok"

    async def release_http(self, service: dict[str, Any]) -> None:
        config = service["release"].get("http") or {}
        url = self._url(service, config.get("path", "/"))
        method = config.get("method", "POST").upper()
        headers = config.get("headers") or {}
        body = config.get("body") or ""
        async with self.session.request(
            method, url, headers=headers, data=body, timeout=aiohttp.ClientTimeout(total=15)
        ) as response:
            await response.read()

    # ---------------------------------------------------------------- shell
    async def run_shell(
        self,
        command: str,
        cwd: str,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        full_env = {**os.environ, **env} if env else None

        # Windows: 不传 CREATE_NO_WINDOW 会在每次执行命令时弹出黑色 cmd 窗口
        kwargs: dict[str, Any] = {}
        if IS_WIN:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        process = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd or None,
            env=full_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **kwargs,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            if IS_WIN:
                # Windows 上 process.kill() 只杀 cmd.exe 本身，子进程树不终止；
                # taskkill /F /T 可以递归结束整棵进程树
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                    capture_output=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            else:
                process.kill()
            await process.communicate()
            raise BackendError(f"命令超时: {command}") from None
        output = _decode_output(stdout + stderr).strip()
        return process.returncode or 0, output
