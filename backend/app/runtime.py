"""运行时：状态采集、释放执行、给 UI 的快照。"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any

import aiohttp

from . import gpu, sysinfo
from .clients import BackendClient, BackendError
from .config import ConfigStore
from .events import EventLog
from .lease import LeaseManager


class Runtime:
    def __init__(self, store: ConfigStore):
        self.store = store
        self.events = EventLog()
        self.lease = LeaseManager(self)
        self.session: aiohttp.ClientSession | None = None
        self.client: BackendClient | None = None
        self.gpus: list[dict[str, Any]] = []
        self.system: dict[str, Any] | None = None
        self.health: dict[str, dict[str, Any]] = {}
        self.models: dict[str, list[dict[str, Any]]] = {}
        self.queues: dict[str, dict[str, int]] = {}
        self.strata: dict[str, dict[str, Any]] = {}
        self._strata_warned: set[str] = set()
        self.started_at = time.time()
        self.on_config_applied = None
        self._poll_task: asyncio.Task | None = None
        self.busy_until: dict[str, float] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._gpu_error: str | None = None
        self._sys_error: str | None = None

    # ---------------------------------------------------------------- life
    async def start(self) -> None:
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, connect=10, sock_read=None),
            auto_decompress=False,
        )
        self.client = BackendClient(self.session)
        for service in self.store.data["services"]:
            sid = service["id"]
            self.health[sid] = {"online": False, "latencyMs": 0, "at": 0.0, "version": None}
            self.models[sid] = []
            self.queues[sid] = {"running": 0, "pending": 0}
            self.strata[sid] = {
                "loaded": None,
                "model": None,
                "engine": None,
                "inFlight": 0,
                "pending": 0,
            }

        await self.refresh(force_health=True)
        await self.lease.start()
        self._poll_task = asyncio.create_task(self._poll_loop())
        self.log("INFO", "gateway", "网关启动完成")

    async def stop(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        await self.lease.stop()
        if self.session:
            await self.session.close()

    def log(self, level: str, service: str, message: str, duration_ms: int | None = None, switch: bool = False) -> None:
        self.events.add(level, service, message, duration_ms=duration_ms, switch=switch)

    # ---------------------------------------------------------------- polling
    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.log("ERROR", "gateway", f"状态采样失败: {exc!r}")
            await asyncio.sleep(1)

    async def refresh(self, force_health: bool = False) -> None:
        assert self.client is not None
        cfg = self.store.data
        # 显存采样失败不影响健康检查和管理界面；只在错误变化时记一次日志
        self.gpus = await self._safe_sample()
        self.system = await self._safe_system()

        # 各服务的健康检查、模型/队列查询互不依赖，并发执行，避免离线服务串行等待
        await asyncio.gather(
            *(self._refresh_service(service, force_health) for service in cfg["services"])
        )

    async def _refresh_service(self, service: dict[str, Any], force_health: bool) -> None:
        assert self.client is not None
        sid = service["id"]
        health = self.health.setdefault(
            sid, {"online": False, "latencyMs": 0, "at": 0.0, "version": None}
        )
        now = time.time()

        async def refresh_health() -> None:
            if not force_health and now - health["at"] < float(service["health"]["intervalSec"]):
                return
            ok, latency, body = await self.client.health(service)
            was_online = health["online"]
            health.update(
                online=ok,
                latencyMs=max(1, latency),
                at=now,
                version=self._parse_version(service, body),
            )
            if ok != was_online:
                self.log(
                    "INFO" if ok else "ERROR",
                    sid,
                    "服务在线" if ok else "健康检查失败，标记离线",
                )

        async def refresh_data() -> None:
            if service["adapter"] == "ollama":
                try:
                    self.models[sid] = await self.client.ollama_ps(service)
                except Exception:  # noqa: BLE001
                    self.models[sid] = []
            elif service["adapter"] == "comfyui":
                try:
                    self.queues[sid] = await self.client.comfy_queue(service)
                except Exception:  # noqa: BLE001
                    self.queues[sid] = {"running": 0, "pending": 0}
            elif service["adapter"] == "strata":
                try:
                    info = await self.client.strata_status(service)
                    self.strata[sid] = info
                    self._strata_warned.discard(sid)
                    parts = [str(p) for p in (info.get("engine"), info.get("model")) if p]
                    if parts:
                        health["version"] = " · ".join(parts)
                except Exception as exc:  # noqa: BLE001
                    self.strata[sid] = {
                        "loaded": None,
                        "model": None,
                        "engine": None,
                        "inFlight": 0,
                        "pending": 0,
                        "error": str(exc),
                    }
                    if sid not in self._strata_warned:
                        self.log(
                            "WARN",
                            sid,
                            f"无法读取 Strata 状态，忙碌判定回退到网关在途请求: {exc}",
                        )
                        self._strata_warned.add(sid)

        await asyncio.gather(refresh_health(), refresh_data())

    @staticmethod
    def _parse_version(service: dict[str, Any], body: bytes) -> str | None:
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, TypeError):
            return None
        if service["adapter"] == "ollama":
            return data.get("version")
        if service["adapter"] == "comfyui":
            return (data.get("system") or {}).get("comfyui_version")
        if service["adapter"] == "strata":
            return data.get("model")
        return None

    async def _safe_sample(self) -> list[dict]:
        """采样 GPU 显存；nvidia-smi 不可用时返回空列表而不抛异常。"""
        devices = self.store.data["gpu"]["devices"]
        try:
            result = await gpu.sample(devices)
            self._gpu_error = None
            return result
        except (RuntimeError, ValueError, IndexError) as exc:
            if str(exc) != getattr(self, "_gpu_error", None):
                self.log("ERROR", "gateway", f"显存采样失败: {exc}")
            self._gpu_error = str(exc)
            return []  # 采样失败时不使用旧数据作显存安全决策

    async def _safe_system(self) -> dict[str, Any] | None:
        """采样系统内存；取不到返回 None，仪表盘就不显示这一行。"""
        try:
            info = await sysinfo.sample()
            self._sys_error = None
            return info
        except Exception as exc:  # noqa: BLE001
            if str(exc) != getattr(self, "_sys_error", None):
                self.log("WARN", "gateway", f"系统内存采样失败: {exc}")
            self._sys_error = str(exc)
            return None

    # ---------------------------------------------------------------- predicates
    def is_busy(self, sid: str | None) -> bool:
        if not sid:
            return False
        if self.lease.inflight.get(sid, 0) > 0:
            return True
        if time.monotonic() < self.busy_until.get(sid, 0.0):
            return True
        service = self.store.service(sid)
        if service:
            if service["adapter"] == "comfyui":
                queue = self.queues.get(sid) or {}
                return (queue.get("running", 0) + queue.get("pending", 0)) > 0
            if service["adapter"] == "strata":
                info = self.strata.get(sid) or {}
                return int(info.get("inFlight", 0) or 0) > 0
        return False

    def note_activity(self, sid: str, seconds: float = 2.0) -> None:
        """ComfyUI 的 /prompt 提交后立刻返回，队列轮询可能漏掉极短任务。"""
        self.busy_until[sid] = max(self.busy_until.get(sid, 0.0), time.monotonic() + seconds)

    def on_busy_policy(self, sid: str) -> str:
        service = self.store.service(sid) or {}
        return (service.get("release") or {}).get("onBusy", "wait")

    def idle_seconds(self, sid: str | None) -> float:
        if not sid:
            return float(self.store.data["lease"]["idleReleaseSec"])
        return self.store.idle_seconds(sid)

    def service_ids(self) -> list[str]:
        return [service["id"] for service in self.store.data["services"]]

    def vram_by_service(self) -> dict[str, int]:
        """当前显存按服务归因的总和（MiB）。"""
        totals: dict[str, int] = {}
        for gpu in self.gpus:
            for sid, amount in (gpu.get("byService") or {}).items():
                try:
                    value = int(amount or 0)
                except (TypeError, ValueError):
                    continue
                if value > 0:
                    totals[sid] = totals.get(sid, 0) + value
        return totals

    async def vram_ready(self, need: int = 2) -> bool:
        threshold = int(self.store.data["gpu"]["freeBelowMiB"])
        streak = 0
        for _ in range(need + 1):
            self.gpus = await self._safe_sample()
            if self.gpus and all(item["usedMiB"] <= threshold for item in self.gpus):
                streak += 1
                if streak >= need:
                    return True
            else:
                streak = 0
            await asyncio.sleep(0.15)
        return False

    # ---------------------------------------------------------------- online / wake
    async def ensure_online(self, sid: str) -> bool:
        if self.health.get(sid, {}).get("online"):
            return True
        result = await self.start_service(sid)
        return bool(result.get("ok"))

    async def start_service(self, sid: str) -> dict[str, Any]:
        service = self.store.service(sid)
        if not service:
            return {"ok": False, "error": "unknown service"}
        health = self.health.get(sid) or {}
        if health.get("online"):
            return {"ok": True, "already": True, "latencyMs": int(health.get("latencyMs", 0))}

        wake = service.get("wake") or {}
        command = (wake.get("command") or "").strip()
        if not command:
            return {"ok": False, "error": "未配置启动命令"}

        lock = self._start_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            if self.health.get(sid, {}).get("online"):
                return {"ok": True, "already": True, "latencyMs": 0}

            timeout = float(wake.get("timeoutSec", 90))
            self.log("INFO", sid, f"执行启动命令: {command}")
            try:
                code, output = await self.client.run_shell(
                    command,
                    wake.get("cwd", "") or "",
                    timeout,
                    wake.get("env") or None,
                )
            except Exception as exc:  # noqa: BLE001
                self.log("ERROR", sid, f"启动命令失败: {exc!r}")
                return {"ok": False, "error": str(exc)}

            if code != 0:
                self.log("ERROR", sid, f"启动命令退出码 {code}: {output[:200]}")
                return {"ok": False, "error": output or f"exit {code}"}

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                ok, latency, body = await self.client.health(service)
                if ok:
                    self.health[sid] = {
                        "online": True,
                        "latencyMs": max(1, latency),
                        "at": time.time(),
                        "version": self._parse_version(service, body),
                    }
                    self.log("INFO", sid, "服务已就绪")
                    return {"ok": True, "already": False, "latencyMs": max(1, latency)}
                await asyncio.sleep(1)

            self.log("ERROR", sid, "启动超时")
            return {"ok": False, "error": "启动超时"}

    # ---------------------------------------------------------------- release
    async def release_service(self, sid: str, force: bool = False) -> dict[str, Any]:
        service = self.store.service(sid)
        if not service:
            return {"ok": False, "freedMiB": 0, "durationMs": 0, "error": "unknown service"}

        busy = self.is_busy(sid)
        if busy and force:
            await self._force_stop(sid)
            await self._wait_idle(sid, 10.0)
        elif busy:
            waited = await self._wait_idle(sid, float(service["release"]["busyTimeoutSec"]))
            if not waited:
                self.log("WARN", sid, "等待任务结束超时，放弃释放")
                return {"ok": False, "freedMiB": 0, "durationMs": 0, "error": "busy timeout"}

        before = gpu.total_used(await self._safe_sample())
        started = time.monotonic()
        mode = service["release"]["mode"]

        try:
            if mode == "builtin":
                if service["adapter"] == "ollama":
                    count = await self.client.unload_ollama(service)
                    self.log("INFO", sid, f"已卸载 {count} 个模型")
                elif service["adapter"] == "strata":
                    wait_s = min(5.0, max(1.0, float(service["release"]["timeoutSec"])))
                    result = await self.client.unload_strata(service, wait_s=wait_s)
                    self.log("INFO", sid, f"已调用 /unload（{result}）")
                else:
                    await self.client.free_comfy(service)
                    self.log("INFO", sid, "已调用 /free 卸载模型")
            elif mode == "http":
                await self.client.release_http(service)
                self.log("INFO", sid, "自定义释放接口已调用")
            elif mode == "shell":
                shell = service["release"].get("shell") or {}
                code, output = await self.client.run_shell(
                    shell.get("command", ""),
                    shell.get("cwd", ""),
                    float(service["release"]["timeoutSec"]),
                )
                self.log("INFO" if code == 0 else "ERROR", sid, f"释放命令退出码 {code} {output[:160]}")
        except (BackendError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            self.log("ERROR", sid, f"释放失败: {exc!r}")
            return {"ok": False, "freedMiB": 0, "durationMs": int((time.monotonic() - started) * 1000)}

        ok = True
        if service["release"]["verify"] == "vram":
            ok = await self._wait_vram(float(service["release"]["timeoutSec"]))
            if not ok:
                self.log("ERROR", sid, "释放后显存仍高于阈值")

        after = gpu.total_used(self.gpus)
        duration_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": ok,
            "freedMiB": max(0, before - after),
            "durationMs": duration_ms,
        }

    async def _wait_idle(self, sid: str, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        service = self.store.service(sid) or {}
        while time.monotonic() < deadline:
            if service.get("adapter") == "comfyui":
                try:
                    self.queues[sid] = await self.client.comfy_queue(service)
                except Exception:  # noqa: BLE001
                    pass
            elif service.get("adapter") == "strata":
                try:
                    self.strata[sid] = await self.client.strata_status(service)
                except Exception:  # noqa: BLE001
                    pass
            if not self.is_busy(sid):
                return True
            await asyncio.sleep(0.25)
        return not self.is_busy(sid)

    async def _force_stop(self, sid: str) -> None:
        service = self.store.service(sid)
        if not service:
            return
        if service["adapter"] == "comfyui":
            try:
                await self.client.interrupt_comfy(service)
                await self.client.clear_comfy(service)
                self.log("WARN", sid, "已中断运行中任务并清空排队")
            except Exception as exc:  # noqa: BLE001
                self.log("ERROR", sid, f"中断失败: {exc!r}")
        else:
            aborted = self.lease.abort_streams(sid)
            self.log("WARN", sid, f"已断开 {aborted} 个在途请求")

    async def _wait_vram(self, timeout: float) -> bool:
        threshold = int(self.store.data["gpu"]["freeBelowMiB"])
        deadline = time.monotonic() + timeout
        streak = 0
        while time.monotonic() < deadline:
            self.gpus = await self._safe_sample()
            if self.gpus and all(item["usedMiB"] <= threshold for item in self.gpus):
                streak += 1
                if streak >= 2:
                    return True
            else:
                streak = 0
            await asyncio.sleep(0.3)
        return False

    # ---------------------------------------------------------------- actions
    async def test_service(self, sid: str) -> dict[str, Any]:
        service = self.store.service(sid)
        if not service:
            return {"ok": False, "latencyMs": 0, "error": "unknown service"}
        ok, latency, body = await self.client.health(service)
        version = self._parse_version(service, body)
        if ok and service["adapter"] == "strata":
            try:
                info = await self.client.strata_status(service)
                parts = [str(p) for p in (info.get("engine"), info.get("model")) if p]
                if parts:
                    version = " · ".join(parts)
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": ok,
            "latencyMs": max(1, latency),
            "version": version,
        }

    def preview_release(self, sid: str) -> list[dict[str, str]]:
        service = self.store.service(sid)
        if not service:
            return []
        steps: list[dict[str, str]] = []
        release = service["release"]

        if release.get("onBusy", "wait") == "wait":
            subject = (
                "在途生成请求"
                if service["adapter"] in ("ollama", "strata")
                else "运行或排队中的任务"
            )
            steps.append(
                {
                    "text": f"若仍有{subject}，等待其结束"
                    f"（最长 {release.get('busyTimeoutSec', 600)}s，超时放弃切换）"
                }
            )
        elif service["adapter"] == "comfyui":
            steps.append({"text": "中断当前任务", "code": "POST /interrupt"})
            steps.append({"text": "清空排队任务", "code": 'POST /queue {"clear":true}'})
        else:
            steps.append({"text": "断开正在生成的请求"})

        if release["mode"] == "builtin":
            if service["adapter"] == "ollama":
                steps.append({"text": "读取已加载模型", "code": "GET /api/ps"})
                steps.append(
                    {"text": "逐个卸载，keep_alive 置 0", "code": 'POST /api/generate {"keep_alive":0}'}
                )
            elif service["adapter"] == "strata":
                steps.append({"text": "读取 Strata 运行状态", "code": "GET /v1/status"})
                steps.append({"text": "卸载模型并释放显存", "code": "POST /unload"})
            else:
                steps.append({"text": "确认队列没有运行中任务", "code": "GET /queue"})
                steps.append(
                    {
                        "text": "卸载模型并释放显存",
                        "code": 'POST /free {"unload_models":true,"free_memory":true}',
                    }
                )
        elif release["mode"] == "http":
            http = release.get("http") or {}
            steps.append(
                {
                    "text": "调用自定义释放接口",
                    "code": f"{http.get('method', 'POST')} {http.get('path', '/')}",
                }
            )
        else:
            shell = release.get("shell") or {}
            steps.append({"text": "执行本地命令", "code": shell.get("command") or "未配置"})

        if release["verify"] == "vram":
            steps.append(
                {
                    "text": f"轮询 nvidia-smi，各卡占用 ≤ "
                    f"{self.store.data['gpu']['freeBelowMiB']} MB"
                }
            )
        steps.append(
            {
                "text": f"超时 {release['timeoutSec']}s · 重试 {release['retries']} 次 · "
                f"失败{'继续' if self.store.data['lease']['onReleaseFailure'] == 'proceed' else '中止'}切换"
            }
        )
        return steps

    # ---------------------------------------------------------------- config
    async def save_config(self, data: dict[str, Any]) -> dict[str, Any]:
        self.store.save(data)
        self.log("INFO", "gateway", "配置已保存并应用")
        if self.on_config_applied:
            await self.on_config_applied()
        return self.store.data

    # ---------------------------------------------------------------- snapshot
    def state(self) -> dict[str, Any]:
        lease = self.lease.snapshot()
        holder = lease["holder"]
        now_ms = int(time.time() * 1000)
        busy = bool(holder) and self.is_busy(holder)
        idle = self.idle_seconds(holder) if holder else float(self.store.data["lease"]["idleReleaseSec"])
        expires = lease["expiresAt"] if holder else 0

        queue_by_service: dict[str, list[dict[str, Any]]] = {}
        for item in lease["queue"]:
            queue_by_service.setdefault(item["serviceId"], []).append(item)

        services = []
        for service in self.store.data["services"]:
            sid = service["id"]
            health = self.health.get(sid, {"online": False, "latencyMs": 0})
            queue = self.queues.get(sid, {"running": 0, "pending": 0})
            waiting = queue_by_service.get(sid, [])
            if not health["online"]:
                status = "offline"
            elif holder == sid:
                status = "holding"
            elif waiting:
                status = "queued"
            else:
                status = "idle"

            if service["adapter"] == "ollama":
                running = self.lease.inflight.get(sid, 0)
                pending = 0
            elif service["adapter"] == "strata":
                info = self.strata.get(sid) or {}
                running = max(
                    self.lease.inflight.get(sid, 0), int(info.get("inFlight", 0) or 0)
                )
                pending = int(info.get("pending", 0) or 0)
            else:
                running = queue.get("running", 0)
                pending = queue.get("pending", 0)

            services.append(
                {
                    "id": sid,
                    "online": bool(health["online"]),
                    "latencyMs": int(health.get("latencyMs", 0)),
                    "state": status,
                    "vramMiB": sum(g.get("byService", {}).get(sid, 0) for g in self.gpus),
                    "runningTasks": running,
                    "pendingTasks": pending,
                    "queueDepth": len(waiting),
                }
            )

        return {
            "lease": {
                "holder": holder,
                "sourceIp": lease["sourceIp"],
                "startedAt": lease["startedAt"],
                "expiresAt": expires,
                "idleReleaseSec": int(idle),
            },
            "queue": [
                {"serviceId": item["serviceId"], "ip": item["ip"], "since": item["since"]}
                for item in lease["queue"]
            ],
            "services": services,
            "system": self.system,
            "gpus": self.gpus,
            "events": self.events.snapshot(),
            "switchDurations": lease["switchDurations"],
            "uptimeSec": int(time.time() - self.started_at),
            "platform": "windows" if sys.platform == "win32" else "linux",
        }
