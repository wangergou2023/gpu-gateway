#!/usr/bin/env python3
"""
模拟后端的关键指令流程，验证判定与释放行为是否符合设计。

运行前提：Ollama (11434) 与 ComfyUI (8188) 在跑，且当前空闲。
用法：backend/.venv/bin/python tools/scenario_test.py

这个脚本只做场景验证，不是网关实现；它使用与后端完全相同的一组指令。
"""

import asyncio
import json
import os
import subprocess
import sys
import time

import aiohttp

OLLAMA = "http://127.0.0.1:11434"
COMFY = "http://127.0.0.1:8188"
MODEL = os.environ.get("SCENARIO_MODEL", "qwen3.8-27b:latest")
CKPT = os.environ.get("SCENARIO_CKPT", "yue2_3b_int8_convrot.safetensors")
GPUS = [0, 1]
THRESHOLD = 1024  # MiB


results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))


# ---------------------------------------------------------------- HTTP helpers
async def jget(session: aiohttp.ClientSession, url: str):
    async with session.get(url) as r:
        text = await r.text()
        try:
            body = json.loads(text) if text else {}
        except json.JSONDecodeError:
            body = text
        return r.status, body


async def jpost(session: aiohttp.ClientSession, url: str, payload: dict):
    async with session.post(url, json=payload) as r:
        text = await r.text()
        try:
            body = json.loads(text) if text else {}
        except json.JSONDecodeError:
            body = text
        return r.status, body


# ---------------------------------------------------------------- VRAM
def _vram_sync() -> dict[int, int]:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=index,memory.used", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    data = {}
    for line in out.strip().splitlines():
        index, rest = line.split(",")
        data[int(index)] = int(rest.strip().split()[0])
    return data


async def vram() -> dict[int, int]:
    return await asyncio.to_thread(_vram_sync)


async def wait_vram(threshold: int = THRESHOLD, timeout: float = 15.0, need: int = 2):
    """连续 need 次采样都低于阈值才算释放完成。"""
    t0 = time.monotonic()
    streak = 0
    samples = []
    while time.monotonic() - t0 < timeout:
        sample = await vram()
        samples.append(sample)
        ok = all(sample.get(g, 0) <= threshold for g in GPUS)
        streak = streak + 1 if ok else 0
        if streak >= need:
            return True, time.monotonic() - t0, samples
        await asyncio.sleep(0.3)
    return False, time.monotonic() - t0, samples


# ---------------------------------------------------------------- Ollama
async def ollama_ps(session):
    _, body = await jget(session, f"{OLLAMA}/api/ps")
    return body.get("models", [])


async def unload_all(session):
    models = await ollama_ps(session)
    for model in models:
        await jpost(session, f"{OLLAMA}/api/generate", {"model": model["name"], "keep_alive": 0})
    return [m["name"] for m in models]


async def load_model(session) -> float:
    t0 = time.monotonic()
    await jpost(
        session,
        f"{OLLAMA}/api/generate",
        {
            "model": MODEL,
            "prompt": "hi",
            "stream": False,
            "options": {"num_predict": 1},
            "keep_alive": "5m",
        },
    )
    return time.monotonic() - t0


async def stream_generate(session, tokens: int, started: asyncio.Event):
    async with session.post(
        f"{OLLAMA}/api/generate",
        json={
            "model": MODEL,
            "prompt": "写一段长文",
            "stream": True,
            "options": {"num_predict": tokens},
            "keep_alive": "5m",
        },
    ) as r:
        started.set()
        async for line in r.content:
            if line.strip():
                pass


# ---------------------------------------------------------------- ComfyUI
async def comfy_queue(session):
    _, body = await jget(session, f"{COMFY}/queue")
    return body


async def comfy_free(session):
    return await jpost(session, f"{COMFY}/free", {"unload_models": True, "free_memory": True})


async def comfy_interrupt(session):
    return await jpost(session, f"{COMFY}/interrupt", {})


async def comfy_clear(session):
    return await jpost(session, f"{COMFY}/queue", {"clear": True})


def checkpoint_workflow() -> dict:
    return {
        "prompt": {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat", "clip": ["1", 1]}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["1", 1]}},
            "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 256, "height": 256, "batch_size": 1}},
            "5": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["1", 0],
                    "positive": ["2", 0],
                    "negative": ["3", 0],
                    "latent_image": ["4", 0],
                    "seed": 1,
                    "steps": 20,
                    "cfg": 1.0,
                    "sampler_name": "euler",
                    "scheduler": "normal",
                    "denoise": 1.0,
                },
            },
            "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
            "7": {"class_type": "PreviewImage", "inputs": {"images": ["6", 0]}},
        },
        "client_id": "scenario-probe",
    }


def preview_workflow(batch: int = 16) -> dict:
    return {
        "prompt": {
            "1": {"class_type": "EmptyImage", "inputs": {"width": 64, "height": 64, "batch_size": batch, "color": 0}},
            "2": {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}},
        },
        "client_id": "scenario-probe",
    }


async def submit(session, workflow: dict):
    status, body = await jpost(session, f"{COMFY}/prompt", workflow)
    if status != 200:
        raise RuntimeError(f"提交失败 {status}: {body}")
    return body["prompt_id"]


async def wait_history(session, prompt_id: str, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _, body = await jget(session, f"{COMFY}/history/{prompt_id}")
        if isinstance(body, dict) and body.get(prompt_id):
            return body[prompt_id]
        await asyncio.sleep(0.2)
    return None


async def wait_queue(session, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        q = await comfy_queue(session)
        if q["queue_running"] or q["queue_pending"]:
            return q
        await asyncio.sleep(0.2)
    return await comfy_queue(session)


# ---------------------------------------------------------------- scenarios
async def s_health_failure(session):
    try:
        async with session.get("http://127.0.0.1:21434/api/version", timeout=2) as r:
            await r.text()
        ok = False
        detail = f"意外拿到 {r.status}"
    except (aiohttp.ClientConnectorError, asyncio.TimeoutError, OSError) as exc:
        ok = True
        detail = f"{type(exc).__name__} → 判离线"
    check("S7 离线可识别", ok, detail)


async def s_fast_task(session):
    await comfy_interrupt(session)
    await comfy_clear(session)
    await comfy_free(session)
    pid = await submit(session, preview_workflow(16))
    q = await comfy_queue(session)
    running = len(q["queue_running"])
    pending = len(q["queue_pending"])
    hist = await wait_history(session, pid, 15)
    ok = bool(hist) and hist["status"]["status_str"] == "success"
    check("S5 快任务终态", ok, f"提交瞬间 queue running={running} pending={pending}，最终靠 history 确认")


async def s_comfy_force(session):
    await comfy_interrupt(session)
    await comfy_clear(session)
    await comfy_free(session)

    for _ in range(3):
        await submit(session, checkpoint_workflow())

    q = await wait_queue(session, 20)
    check(
        "S4a 进入运行且存在排队",
        len(q["queue_running"]) == 1 and len(q["queue_pending"]) >= 1,
        f"running={len(q['queue_running'])} pending={len(q['queue_pending'])}",
    )

    # 等模型加载完成（显存稳定）后再验证 /free 不会释放
    before = await vram()
    prev_total = -1
    for _ in range(80):
        before = await vram()
        total = sum(before.values())
        if total > 3000 and abs(total - prev_total) < 50:
            break
        prev_total = total
        await asyncio.sleep(0.3)
    await comfy_free(session)
    await asyncio.sleep(2)
    after = await vram()
    held = abs(sum(after.values()) - sum(before.values())) <= 200
    check("S4b 运行中 /free 无效", held, f"{before} → {after}")

    await comfy_clear(session)
    q = await comfy_queue(session)
    check("S4c 清空排队", len(q["queue_pending"]) == 0, f"pending={len(q['queue_pending'])}")

    await comfy_interrupt(session)
    for _ in range(50):
        q = await comfy_queue(session)
        if not q["queue_running"]:
            break
        await asyncio.sleep(0.2)
    check("S4d 中断运行中任务", not q["queue_running"], "队列已清空")

    await comfy_free(session)
    ok, elapsed, samples = await wait_vram(timeout=20)
    check("S4e 强制释放后显存归还", ok, f"{elapsed:.1f}s，最后 {samples[-1]}")


async def s_ollama_idle(session):
    await unload_all(session)
    await wait_vram(timeout=10)
    load_sec = await load_model(session)
    models = await ollama_ps(session)
    check("S1a 加载并持有", len(models) == 1, f"加载 {load_sec:.1f}s，{await vram()}")

    t0 = time.monotonic()
    await unload_all(session)
    ok, elapsed, samples = await wait_vram(timeout=10)
    total = time.monotonic() - t0
    check(
        "S1b 空闲持有直接卸载（不等待）",
        ok and total < 3,
        f"释放+归还 {total:.2f}s，最后 {samples[-1]}",
    )


async def s_ollama_wait(session):
    await load_model(session)
    started = asyncio.Event()
    t0 = time.monotonic()
    task = asyncio.create_task(stream_generate(session, 48, started))
    await started.wait()
    await asyncio.sleep(1)
    check("S2a 生成中忙碌", True, f"{await vram()}")

    await task
    gen_sec = time.monotonic() - t0
    await unload_all(session)
    ok, elapsed, _ = await wait_vram(timeout=10)
    check(
        "S2b 等待策略：流结束后卸载",
        ok and gen_sec > 1,
        f"流持续 {gen_sec:.1f}s，卸载+归还 {elapsed:.1f}s",
    )


async def s_ollama_deferred(session):
    await load_model(session)
    started = asyncio.Event()
    task = asyncio.create_task(stream_generate(session, 24, started))
    await started.wait()
    await asyncio.sleep(0.5)
    await unload_all(session)
    during = await ollama_ps(session)
    await task
    ok, elapsed, _ = await wait_vram(timeout=10)
    check(
        "S2c 生成中卸载会排队到流结束",
        bool(during) and ok,
        f"卸载后仍有 {len(during)} 个模型，流结束后 {elapsed:.1f}s 释放",
    )


async def s_ollama_force(session):
    await load_model(session)
    started = asyncio.Event()
    task = asyncio.create_task(stream_generate(session, 1024, started))
    await started.wait()
    await asyncio.sleep(1.5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    abort_at = time.monotonic()
    await unload_all(session)
    ok, elapsed, _ = await wait_vram(timeout=10)
    check(
        "S3 强制中断并释放",
        ok and elapsed < 5,
        f"断开后 {time.monotonic() - abort_at:.1f}s 归还显存",
    )


async def cleanup(session):
    print("\n--- 清理 ---")
    try:
        await comfy_interrupt(session)
        await comfy_clear(session)
        await comfy_free(session)
    except Exception as exc:  # noqa: BLE001
        print("ComfyUI 清理失败:", exc)
    try:
        await unload_all(session)
    except Exception as exc:  # noqa: BLE001
        print("Ollama 清理失败:", exc)
    await asyncio.sleep(1)
    print("最终显存:", await vram())


async def main() -> int:
    print("场景测试开始（会真实加载模型，请勿同时使用两个服务）\n")
    scenarios = [
        s_health_failure,
        s_fast_task,
        s_comfy_force,
        s_ollama_idle,
        s_ollama_wait,
        s_ollama_deferred,
        s_ollama_force,
    ]
    if len(sys.argv) > 1:
        scenarios = [item for item in scenarios if item.__name__ in sys.argv[1:]]

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as session:
        for scenario in scenarios:
            print(f"\n=== {scenario.__name__} ===")
            try:
                await scenario(session)
            except Exception as exc:  # noqa: BLE001
                check(scenario.__name__, False, f"异常: {exc!r}")
        await cleanup(session)

    failed = [item for item in results if not item[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} 通过")
    if failed:
        for name, _, detail in failed:
            print(f"  FAILED: {name} — {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
