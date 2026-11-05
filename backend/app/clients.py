"""与 Ollama / ComfyUI 交互的客户端。"""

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
    async def get(self, url: str, timeout: float = 5.0) -> tuple[int, bytes, float]:
        t0 = time.perf_counter()
        async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as response:
            body = await response.read()
            return response.status, body, (time.perf_counter() - t0) * 1000

    async def post(self, url: str, payload: dict[str, Any], timeout: float = 30.0) -> tuple[int, Any]:
        async with self.session.post(
            url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)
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
