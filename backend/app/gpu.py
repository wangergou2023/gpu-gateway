"""GPU 显存采样与按服务归因。"""

from __future__ import annotations

import asyncio
import pathlib
import subprocess
from typing import Any


def _run(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"nvidia-smi 退出码 {result.returncode}")
    return result.stdout


def _classify(pid: int) -> str:
    try:
        raw = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return "system"
    command = raw.replace(b"\0", b" ").decode(errors="ignore").lower()
    if "ollama" in command:
        return "ollama"
    if "comfyui" in command:
        return "comfyui"
    return "system"


def _sample_sync(devices: list[int]) -> list[dict[str, Any]]:
    gpu_rows = _run(
        [
            "nvidia-smi",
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
                "nvidia-smi",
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

    selected = [gpus[idx] for idx in sorted(gpus) if idx in devices]
    for gpu in selected:
        service_total = sum(
            amount for owner, amount in gpu["byService"].items() if owner != "system"
        )
        gpu["systemMiB"] = max(0, gpu["usedMiB"] - service_total)
    return selected


async def sample(devices: list[int]) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_sample_sync, devices)


def total_used(gpus: list[dict[str, Any]]) -> int:
    return sum(gpu.get("usedMiB", 0) for gpu in gpus)
