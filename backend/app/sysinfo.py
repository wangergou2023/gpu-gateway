"""系统内存采样。

GPU 显存走 nvidia-smi，系统内存走 /proc/meminfo（Linux）或 psutil（Windows）。
取不到就返回 None —— 仪表盘隐藏这一行，绝不让页面因为缺一块数据而挂掉。
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

_MiB = 1024 * 1024


def _from_proc_meminfo() -> dict[str, Any] | None:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            rows: dict[str, int] = {}
            for line in handle:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    rows[key.strip()] = int(parts[0])  # 单位 kB
    except (OSError, ValueError):
        return None

    total = rows.get("MemTotal", 0)
    if not total:
        return None
    # 有 MemAvailable 就用它：它已经扣掉不可回收的缓存，比 MemFree 靠谱得多
    available = rows.get("MemAvailable") or rows.get("MemFree", 0)
    swap_total = rows.get("SwapTotal", 0)
    swap_free = rows.get("SwapFree", 0)
    return {
        "memTotalMiB": total // 1024,
        "memAvailableMiB": available // 1024,
        "memUsedMiB": max(0, total - available) // 1024,
        "memFreeMiB": rows.get("MemFree", 0) // 1024,
        "swapTotalMiB": swap_total // 1024,
        "swapUsedMiB": max(0, swap_total - swap_free) // 1024,
        "source": "proc-meminfo",
    }


def _from_psutil() -> dict[str, Any] | None:
    try:
        import psutil
    except ImportError:
        return None
    try:
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
    except Exception:  # noqa: BLE001 - psutil 在受限环境里可能抛
        return None
    used = int(mem.total - mem.available)
    return {
        "memTotalMiB": int(mem.total // _MiB),
        "memAvailableMiB": int(mem.available // _MiB),
        "memUsedMiB": max(0, used) // _MiB,
        "memFreeMiB": int(mem.free // _MiB),
        "swapTotalMiB": int(swap.total // _MiB),
        "swapUsedMiB": int(swap.used // _MiB),
        "source": "psutil",
    }


def _sample_sync() -> dict[str, Any] | None:
    if sys.platform != "win32":
        info = _from_proc_meminfo()
        if info is not None:
            return info
    return _from_psutil()


async def sample() -> dict[str, Any] | None:
    """读内存信息（几百字节的文件读，丢线程池避免阻塞事件循环）。"""
    return await asyncio.to_thread(_sample_sync)
