"""GPU 显存采样与按服务归因。"""

from __future__ import annotations

import asyncio
import locale
import pathlib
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
    return "system"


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

    for line in app_rows.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        uuid, pid_raw, memory = parts[0], parts[1], parts[2]
        # Windows 的 WDDM 驱动多半不给按进程的显存占用，整行都是 [N/A]，跳过即可
        if pid_raw in ("[N/A]", "") or memory in ("[N/A]", ""):
            continue
        idx = uuid_to_index.get(uuid)
        if idx is None:
            continue
        try:
            used = int(float(memory))
        except ValueError:
            continue
        owner = _classify(int(pid_raw))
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
        gpu["systemMiB"] = max(0, gpu["usedMiB"] - service_total)
    return selected


async def sample(devices: Any) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_sample_sync, devices)


def total_used(gpus: list[dict[str, Any]]) -> int:
    return sum(gpu.get("usedMiB", 0) for gpu in gpus)
