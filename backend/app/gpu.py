"""GPU 显存采样与按服务归因。"""

from __future__ import annotations

import asyncio
import locale
import pathlib
import re
import subprocess
import sys
from typing import Any

IS_WIN = sys.platform == "win32"

# Windows 下 nvidia-smi 常不在 PATH 里（默认装在 System32 或 Program Files\NVIDIA Corporation\NVSMI）
_NVSMI_FALLBACKS = (
    r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
    r"C:\Windows\System32\nvidia-smi.exe",
)


def _decode(raw: bytes) -> str:
    """nvidia-smi 在 Windows 上按 ANSI 代码页输出，Linux 上是 UTF-8。"""
    for encoding in ("utf-8", locale.getpreferredencoding(False) or "utf-8"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _nvidia_smi() -> str:
    import shutil

    found = shutil.which("nvidia-smi")
    if found:
        return found
    if IS_WIN:
        for candidate in _NVSMI_FALLBACKS:
            if pathlib.Path(candidate).exists():
                return candidate
    return "nvidia-smi"


def _run(args: list[str]) -> str:
    try:
        result = subprocess.run(
            [_nvidia_smi(), *args],
            capture_output=True,
            timeout=10,
            # Windows 下不加 CREATE_NO_WINDOW 会闪黑框；每次采样都起一个进程，很显眼
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        raise RuntimeError("未找到 nvidia-smi，请确认已安装 NVIDIA 驱动并在 PATH 中") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"nvidia-smi 执行失败: {exc}") from exc
    if result.returncode != 0:
        message = _decode(result.stderr).strip() or f"nvidia-smi 退出码 {result.returncode}"
        raise RuntimeError(message)
    return _decode(result.stdout)


def _command_line(pid: int) -> str:
    """取进程命令行；Linux 读 /proc，Windows 走 psutil。取不到返回空串。"""
    if not IS_WIN:
        try:
            raw = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return ""
        return raw.replace(b"\0", b" ").decode(errors="ignore")

    try:
        import psutil
    except ImportError:
        return ""

    try:
        process = psutil.Process(pid)
    except Exception:  # noqa: BLE001 - 进程已退出
        return ""
    try:
        parts = process.cmdline()
        if parts:
            return " ".join(parts)
    except Exception:  # noqa: BLE001 - 其它用户/服务账户的进程读命令行会 AccessDenied
        pass
    # 退回可执行文件路径，再退回进程名（name 对受保护进程通常也能读）
    for getter in (process.exe, process.name):
        try:
            value = getter()
        except Exception:  # noqa: BLE001
            continue
        if value:
            return value
    return ""


def _classify(pid: int) -> str:
    command = _command_line(pid).lower()
    if not command:
        return "system"
    if "ollama" in command:
        return "ollama"
    if "comfyui" in command:
        return "comfyui"
    if "strata" in command:
        return "strata"
    return "system"


_PDH_FMT_LARGE = 0x00000400
_PDH_MORE_DATA = -2147481646  # 0x800007D2 as signed LONG
_PDH_PROC_RE = re.compile(
    r"^pid_(\d+)_luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)_phys_\d+$"
)
_PDH_ADAPTER_RE = re.compile(
    r"^luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)_phys_\d+$"
)


def _windows_gpu_counters() -> tuple[dict[int, dict[str, int]], dict[str, int]] | None:
    """用 Windows 性能计数器读取按进程 / 按适配器的专用显存（字节）。

    WDDM 下 nvidia-smi 的 used_memory 常是 [N/A]，但 Windows 10+ 的
    GPU Process Memory / GPU Adapter Memory 计数器仍能给出准确数值。
    取不到（非 Windows / 计数器缺失 / 权限问题）返回 None，由调用方降级。
    """
    if not IS_WIN:
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt

        class _Value(ctypes.Structure):
            _fields_ = [("CStatus", wt.DWORD), ("largeValue", ctypes.c_longlong)]

        class _Item(ctypes.Structure):
            _fields_ = [("szName", wt.LPWSTR), ("FmtValue", _Value)]

        pdh = ctypes.WinDLL("pdh", use_last_error=True)
        pdh.PdhOpenQueryW.argtypes = [
            wt.LPCWSTR,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhOpenQueryW.restype = wt.LONG
        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p,
            wt.LPCWSTR,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.restype = wt.LONG
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhCollectQueryData.restype = wt.LONG
        pdh.PdhGetFormattedCounterArrayW.argtypes = [
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
            ctypes.POINTER(wt.DWORD),
            ctypes.c_void_p,
        ]
        pdh.PdhGetFormattedCounterArrayW.restype = wt.LONG
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        pdh.PdhCloseQuery.restype = wt.LONG

        def query(path: str) -> dict[str, int]:
            handle = ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(handle)) != 0:
                raise OSError("PdhOpenQueryW failed")
            counter = ctypes.c_void_p()
            try:
                if pdh.PdhAddEnglishCounterW(handle, path, 0, ctypes.byref(counter)) != 0:
                    raise OSError("PdhAddEnglishCounterW failed")
                if pdh.PdhCollectQueryData(handle) != 0:
                    raise OSError("PdhCollectQueryData failed")
                size = wt.DWORD(0)
                count = wt.DWORD(0)
                status = pdh.PdhGetFormattedCounterArrayW(
                    counter,
                    _PDH_FMT_LARGE,
                    ctypes.byref(size),
                    ctypes.byref(count),
                    None,
                )
                if status not in (0, _PDH_MORE_DATA):
                    raise OSError(f"PdhGetFormattedCounterArrayW size {status}")
                if not size.value:
                    return {}
                buffer = ctypes.create_string_buffer(size.value)
                status = pdh.PdhGetFormattedCounterArrayW(
                    counter,
                    _PDH_FMT_LARGE,
                    ctypes.byref(size),
                    ctypes.byref(count),
                    buffer,
                )
                if status != 0:
                    raise OSError(f"PdhGetFormattedCounterArrayW data {status}")
                items = ctypes.cast(buffer, ctypes.POINTER(_Item))
                out: dict[str, int] = {}
                for index in range(count.value):
                    name = items[index].szName
                    if name:
                        out[name] = int(items[index].FmtValue.largeValue)
                return out
            finally:
                pdh.PdhCloseQuery(handle)

        process_raw = query(r"\GPU Process Memory(*)\Dedicated Usage")
        adapter_raw = query(r"\GPU Adapter Memory(*)\Dedicated Usage")
        process_mem: dict[int, dict[str, int]] = {}
        for name, value in process_raw.items():
            match = _PDH_PROC_RE.match(name)
            if not match or value <= 0:
                continue
            pid = int(match.group(1))
            process_mem.setdefault(pid, {})[match.group(2).lower()] = value
        adapter_mem: dict[str, int] = {}
        for name, value in adapter_raw.items():
            match = _PDH_ADAPTER_RE.match(name)
            if match and value > 0:
                adapter_mem[match.group(1).lower()] = value
        return process_mem, adapter_mem
    except Exception:  # noqa: BLE001 - 计数器不可用时静默降级
        return None


def _map_luids_to_gpus(
    adapter_mem: dict[str, int], gpus: list[dict[str, Any]]
) -> dict[str, int]:
    """把 PDH 的 LUID 适配器对应到 nvidia-smi 的显卡序号。

    计数器实例只有 LUID、没有 nvidia-smi 的 index；按两者报告的已用显存
    最接近做贪心匹配（同一张卡的数值来自同一驱动，差异通常只有几十 MiB）。
    """
    pairs: list[tuple[float, str, int]] = []
    for luid, amount in adapter_mem.items():
        mib = amount / (1024 * 1024)
        for gpu in gpus:
            pairs.append((abs(mib - float(gpu.get("usedMiB", 0))), luid, gpu["index"]))
    pairs.sort(key=lambda item: item[0])
    mapping: dict[str, int] = {}
    used_gpus: set[int] = set()
    for _, luid, index in pairs:
        if luid in mapping or index in used_gpus:
            continue
        mapping[luid] = index
        used_gpus.add(index)
    return mapping


def _wanted(devices: Any) -> set[int] | None:
    """``None`` = 使用全部显卡。

    空数组 / "auto" / "all" 都表示自动 —— 换机器时不用再去数有几张卡。
    """
    if devices is None or isinstance(devices, str):
        return None
    if isinstance(devices, bool):
        return None
    if isinstance(devices, int):
        return {devices}
    try:
        wanted = {int(item) for item in devices}
    except (TypeError, ValueError):
        return None
    return wanted or None


def _sample_sync(devices: Any) -> list[dict[str, Any]]:
    gpu_rows = _run(
        [
            "--query-gpu=index,uuid,name,memory.total,memory.used",
            "--format=csv,noheader,nounits",
        ]
    )
    gpus: dict[int, dict[str, Any]] = {}
    uuid_to_index: dict[str, int] = {}
    for line in gpu_rows.strip().splitlines():
        index, uuid, name, total, used = [part.strip() for part in line.split(",", 4)]
        idx = int(index)
        uuid_to_index[uuid] = idx
        gpus[idx] = {
            "index": idx,
            "name": name,
            "totalMiB": int(float(total)),
            "usedMiB": int(float(used)),
            "systemMiB": int(float(used)),
            "byService": {},
        }

    try:
        app_rows = _run(
            [
                "--query-compute-apps=gpu_uuid,pid,used_memory",
                "--format=csv,noheader,nounits",
            ]
        )
    except RuntimeError:
        app_rows = ""

    app_entries: list[tuple[int, int, int | None]] = []
    missing_memory = False
    for line in app_rows.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        uuid, pid_raw, memory = parts[0], parts[1], parts[2]
        if pid_raw in ("[N/A]", ""):
            continue
        idx = uuid_to_index.get(uuid)
        if idx is None:
            continue
        try:
            pid = int(pid_raw)
        except ValueError:
            continue
        used: int | None = None
        if memory not in ("[N/A]", ""):
            try:
                used = int(float(memory))
            except ValueError:
                used = None
        if used is None:
            missing_memory = True
        app_entries.append((pid, idx, used))

    attributed_windows = False
    if IS_WIN and missing_memory:
        counters = _windows_gpu_counters()
        if counters is not None:
            process_mem, adapter_mem = counters
            luid_to_index = _map_luids_to_gpus(adapter_mem, list(gpus.values()))
            seen_pids: set[int] = set()
            for pid, _, _ in app_entries:
                if pid in seen_pids:
                    continue
                seen_pids.add(pid)
                entries = process_mem.get(pid)
                if not entries:
                    continue
                owner = _classify(pid)
                if owner == "system":
                    continue
                targets = {idx for p, idx, _ in app_entries if p == pid}
                for luid, amount in entries.items():
                    idx = luid_to_index.get(luid)
                    if idx is None:
                        if len(targets) != 1:
                            continue
                        idx = next(iter(targets))
                    gpu = gpus.get(idx)
                    if gpu is None:
                        continue
                    mib = int(round(amount / (1024 * 1024)))
                    if mib <= 0 or mib > gpu["usedMiB"] + 512:
                        continue
                    gpu["byService"][owner] = gpu["byService"].get(owner, 0) + mib
            attributed_windows = True

    if not attributed_windows:
        for pid, idx, used in app_entries:
            if used is None:
                continue
            owner = _classify(pid)
            if owner == "system":
                continue
            gpu = gpus[idx]
            gpu["byService"][owner] = gpu["byService"].get(owner, 0) + used

    wanted = _wanted(devices)
    selected = [
        gpus[idx] for idx in sorted(gpus) if wanted is None or idx in wanted
    ]
    for gpu in selected:
        service_total = sum(
            amount for owner, amount in gpu["byService"].items() if owner != "system"
        )
        if service_total > gpu["usedMiB"] and service_total > 0:
            scale = gpu["usedMiB"] / service_total
            for owner in list(gpu["byService"]):
                if owner != "system":
                    gpu["byService"][owner] = int(gpu["byService"][owner] * scale)
            service_total = sum(
                amount for owner, amount in gpu["byService"].items() if owner != "system"
            )
        gpu["systemMiB"] = max(0, gpu["usedMiB"] - service_total)
    return selected


async def sample(devices: Any) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_sample_sync, devices)


def total_used(gpus: list[dict[str, Any]]) -> int:
    return sum(gpu.get("usedMiB", 0) for gpu in gpus)
