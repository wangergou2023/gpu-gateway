"""租约状态机：单持有者、排队、空闲释放、强制切换。"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable


class LeaseManager:
    def __init__(self, runtime: Any):
        self.rt = runtime
        self._cond = asyncio.Condition()
        self.holder: str | None = None
        self.inflight: dict[str, int] = {}
        self.waiting: dict[str, dict[str, Any]] = {}
        self.switch_durations: list[float] = []
        self._streams: dict[str, set[Callable[[], None]]] = {}
        self._task: asyncio.Task | None = None

        self.since_wall = 0
        self.last_wall = 0
        self.since_mono = 0.0
        self.last_mono = 0.0
        self.source_ip: str | None = None

    # ---------------------------------------------------------------- life
    async def start(self) -> None:
        self._task = asyncio.create_task(self._sweeper())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    # ---------------------------------------------------------------- tracking
    def begin(self, sid: str) -> None:
        self.inflight[sid] = self.inflight.get(sid, 0) + 1
        self._touch()

    async def end(self, sid: str) -> None:
        self.inflight[sid] = max(0, self.inflight.get(sid, 0) - 1)
        self._touch()
        async with self._cond:
            self._cond.notify_all()

    def register_stream(self, sid: str, closer: Callable[[], None]) -> None:
        self._streams.setdefault(sid, set()).add(closer)

    def unregister_stream(self, sid: str, closer: Callable[[], None]) -> None:
        self._streams.get(sid, set()).discard(closer)

    def abort_streams(self, sid: str) -> int:
        closers = list(self._streams.get(sid, set()))
        for closer in closers:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass
        return len(closers)

    def _touch(self) -> None:
        self.last_mono = time.monotonic()
        self.last_wall = int(time.time() * 1000)

    # ---------------------------------------------------------------- acquire
    async def acquire(self, sid: str, ip: str, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        waited = False
        async with self._cond:
            try:
                while True:
                    if self.holder == sid:
                        self._touch()
                        return True

                    if self.holder is None:
                        if await self._ready(sid):
                            self._grant(sid, ip)
                            return True
                        return False

                    if not self.rt.is_busy(self.holder):
                        await self._release_locked(self.holder, force=False)
                        continue

                    if self.rt.on_busy_policy(self.holder) == "force":
                        await self._release_locked(self.holder, force=True)
                        continue

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.rt.log("WARN", sid, "排队超时，返回 503")
                        return False

                    if not waited:
                        self._add_waiter(sid, ip)
                        self.rt.log("INFO", sid, f"请求排队 · 来源 {ip}")
                        waited = True

                    # 最多等 0.5s 就重新检查一次：ComfyUI 的短任务宽限到期时没有事件通知
                    try:
                        await asyncio.wait_for(self._cond.wait(), min(remaining, 0.5))
                    except asyncio.TimeoutError:
                        if time.monotonic() >= deadline:
                            self.rt.log("WARN", sid, "排队超时，返回 503")
                            return False
            finally:
                if waited:
                    self._remove_waiter(sid)

    async def switch_to(self, target: str, force: bool | None = None) -> bool:
        async with self._cond:
            if self.holder == target:
                self._touch()
                return True
            if self.holder:
                policy = self.rt.on_busy_policy(self.holder)
                await self._release_locked(
                    self.holder, force=(policy == "force") if force is None else force
                )
            if await self._ready(target):
                self._grant(target, "admin")
                return True
            return False

    async def release_now(self, sid: str, force: bool | None = None) -> dict[str, Any]:
        async with self._cond:
            if self.holder != sid:
                return {"ok": True, "freedMiB": 0, "durationMs": 0}
            if force is None:
                force = self.rt.on_busy_policy(sid) == "force"
            return await self._release_locked(sid, force=force)

    # ---------------------------------------------------------------- internals
    async def _ready(self, sid: str) -> bool:
        if not await self.rt.ensure_online(sid):
            self.rt.log("ERROR", "gateway", f"{sid} 不可达，无法授予租约")
            return False
        if not await self.rt.vram_ready():
            known = set(self.rt.service_ids())
            usage = self.rt.vram_by_service()
            target_mib = int(usage.get(sid, 0))
            others = {
                other: amount
                for other, amount in usage.items()
                if other in known and other != sid and amount > 0
            }
            others_total = sum(others.values())
            # 目标服务自己已经持有显存（例如桌面端提前加载了 Strata/ComfyUI
            # 模型，或网关重启后租约为空）：直接授予即可，不需要先清空显存。
            if target_mib > 0 and target_mib >= others_total:
                self.rt.log("INFO", sid, f"显存已由 {sid} 持有，直接授予租约")
                return True
            # 没有租约持有者但其他托管服务还占着显存：自动释放它再授予目标。
            for other, amount in sorted(others.items(), key=lambda item: -item[1]):
                self.rt.log(
                    "INFO", "gateway", f"检测到无租约显存占用 · 释放 {other} · {amount} MiB"
                )
                force = self.rt.on_busy_policy(other) == "force"
                result = await self.rt.release_service(other, force=force)
                if not result.get("ok"):
                    self.rt.log("ERROR", "gateway", f"释放 {other} 失败，无法授予 {sid}")
                    return False
            if await self.rt.vram_ready():
                return True
            usage = self.rt.vram_by_service()
            target_mib = int(usage.get(sid, 0))
            others_total = sum(
                amount for other, amount in usage.items() if other in known and other != sid
            )
            if target_mib > 0 and target_mib >= others_total:
                self.rt.log("INFO", sid, f"显存已由 {sid} 持有，直接授予租约")
                return True
            self.rt.log("ERROR", "gateway", "显存仍高于阈值，暂不授予租约")
            return False
        return True

    def _grant(self, sid: str, ip: str) -> None:
        self.holder = sid
        self.source_ip = ip
        self.since_mono = time.monotonic()
        self.since_wall = int(time.time() * 1000)
        self.last_mono = self.since_mono
        self.last_wall = self.since_wall
        self.rt.log("INFO", sid, f"租约授予 · 来源 {ip} · 空闲释放 {self.rt.idle_seconds(sid):.0f}s")
        self._cond.notify_all()

    async def _release_locked(self, sid: str, force: bool) -> dict[str, Any]:
        started = time.monotonic()
        result = await self.rt.release_service(sid, force=force)
        duration_ms = int((time.monotonic() - started) * 1000)
        self.switch_durations = (self.switch_durations + [duration_ms / 1000.0])[-12:]
        self.rt.log(
            "INFO" if result.get("ok") else "ERROR",
            "gateway",
            f"释放完成 · {sid} · {duration_ms / 1000:.1f}s",
            duration_ms=duration_ms,
            switch=bool(result.get("ok")),
        )
        self.holder = None
        self.source_ip = None
        self.since_mono = 0.0
        self.since_wall = 0
        self.last_mono = 0.0
        self.last_wall = 0
        self._cond.notify_all()
        return result

    def _add_waiter(self, sid: str, ip: str) -> None:
        info = self.waiting.get(sid)
        if info:
            info["count"] += 1
        else:
            self.waiting[sid] = {"count": 1, "since": int(time.time() * 1000), "ip": ip}

    def _remove_waiter(self, sid: str) -> None:
        info = self.waiting.get(sid)
        if not info:
            return
        info["count"] -= 1
        if info["count"] <= 0:
            self.waiting.pop(sid, None)

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            try:
                async with self._cond:
                    if not self.holder:
                        continue
                    if self.rt.is_busy(self.holder):
                        continue
                    idle = time.monotonic() - self.last_mono
                    if idle >= self.rt.idle_seconds(self.holder):
                        await self._release_locked(self.holder, force=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.rt.log("ERROR", "gateway", f"空闲释放异常: {exc!r}")

    # ---------------------------------------------------------------- snapshot
    def snapshot(self) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        busy = bool(self.holder) and self.rt.is_busy(self.holder)
        anchor = now_ms if busy else self.last_wall
        expires = anchor + int(self.rt.idle_seconds(self.holder) * 1000) if self.holder else 0
        queue = [
            {
                "serviceId": sid,
                "ip": info["ip"],
                "since": info["since"],
                "count": info["count"],
            }
            for sid, info in self.waiting.items()
        ]
        return {
            "holder": self.holder,
            "sourceIp": self.source_ip,
            "startedAt": self.since_wall,
            "lastActivityAt": self.last_wall,
            "expiresAt": expires,
            "idleReleaseSec": self.rt.idle_seconds(self.holder) if self.holder else self.rt.store.data["lease"]["idleReleaseSec"],
            "queue": queue,
            "switchDurations": list(self.switch_durations),
        }
