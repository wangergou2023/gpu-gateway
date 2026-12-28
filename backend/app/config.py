"""配置加载与持久化。"""

from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import Any


class ConfigError(ValueError):
    pass


DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "ui": {"host": "127.0.0.1", "port": 9000, "authToken": ""},
    "gpu": {"devices": [], "freeBelowMiB": 2048, "pollMs": 300},
    "lease": {
        "idleReleaseSec": 120,
        "maxWaitSec": 300,
        "policy": "fifo",
        "onReleaseFailure": "abort",
        "starvationSec": 120,
    },
    "services": [
        {
            "id": "ollama",
            "name": "Ollama",
            "enabled": True,
            "adapter": "ollama",
            "backend": "http://127.0.0.1:21434",
            "listen": {"host": "0.0.0.0", "port": 11434},
            "health": {"path": "/api/version", "intervalSec": 5},
            "busy": {"mode": "inflight", "checks": []},
            "release": {
                "mode": "builtin",
                "timeoutSec": 30,
                "retries": 2,
                "verify": "vram",
                "onBusy": "wait",
                "busyTimeoutSec": 600,
            },
            "wake": {
                "command": "",
                "cwd": "",
                "env": {},
                "readyPath": "/api/version",
                "timeoutSec": 90,
            },
            "lease": {"idleReleaseSec": None, "priority": "normal"},
        },
        {
            "id": "comfyui",
            "name": "ComfyUI",
            "enabled": True,
            "adapter": "comfyui",
            "backend": "http://127.0.0.1:18188",
            "listen": {"host": "0.0.0.0", "port": 8188},
            "health": {"path": "/system_stats", "intervalSec": 5},
            "busy": {
                "mode": "http",
                "checks": [
                    {"path": "/queue", "pointer": "/queue_running", "expect": "empty"},
                    {"path": "/queue", "pointer": "/queue_pending", "expect": "empty"},
                ],
            },
            "release": {
                "mode": "builtin",
                "timeoutSec": 30,
                "retries": 2,
                "verify": "vram",
                "onBusy": "wait",
                "busyTimeoutSec": 600,
            },
            "wake": {
                "command": "",
                "cwd": "",
                "env": {},
                "readyPath": "/system_stats",
                "timeoutSec": 90,
            },
            "lease": {"idleReleaseSec": None, "priority": "normal"},
        },
        {
            "id": "strata",
            "name": "Strata",
            "enabled": True,
            "adapter": "strata",
            "backend": "http://127.0.0.1:18500",
            "listen": {"host": "0.0.0.0", "port": 8080},
            "health": {"path": "/health", "intervalSec": 5},
            "busy": {"mode": "inflight", "checks": []},
            "release": {
                "mode": "builtin",
                "timeoutSec": 30,
                "retries": 2,
                "verify": "vram",
                "onBusy": "wait",
                "busyTimeoutSec": 600,
            },
            "wake": {
                "command": "",
                "cwd": "",
                "env": {},
                "readyPath": "/health",
                "timeoutSec": 300,
            },
            "lease": {"idleReleaseSec": None, "priority": "normal"},
            "strata": {"apiKey": ""},
        },
    ],
}


def _default_config_dir() -> pathlib.Path:
    """跨平台配置目录：Windows 用 %APPDATA%，其它保留 ~/.config。"""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return pathlib.Path(appdata) / "gpu-gateway"
        return pathlib.Path.home() / "AppData" / "Roaming" / "gpu-gateway"
    return pathlib.Path.home() / ".config" / "gpu-gateway"


def default_config_path() -> pathlib.Path:
    raw = os.environ.get("GPU_GATEWAY_CONFIG")
    if raw:
        return pathlib.Path(raw).expanduser()
    return _default_config_dir() / "config.json"


def _normalize_gpu_devices(cfg: dict[str, Any]) -> None:
    """把 gpu.devices 归一成 int 数组，空数组表示「自动使用全部显卡」。

    允许手写成 "auto" / null / 单个数字，省得用户去数机器上有几张卡。
    """
    gpu = cfg.setdefault("gpu", {})
    devices = gpu.get("devices")
    if isinstance(devices, str):
        # "auto" / "all" / "" 都按自动处理；其它值忽略
        devices = []
    elif isinstance(devices, bool):
        devices = []
    elif isinstance(devices, int):
        devices = [devices]
    elif not isinstance(devices, list):
        devices = []

    cleaned: list[int] = []
    for item in devices:
        try:
            index = int(item)
        except (TypeError, ValueError):
            continue
        if index >= 0:
            cleaned.append(index)
    gpu["devices"] = sorted(set(cleaned))


def _validate(cfg: dict[str, Any]) -> None:
    for key in ("ui", "gpu", "lease", "services"):
        if key not in cfg:
            raise ConfigError(f"缺少字段: {key}")
    _normalize_gpu_devices(cfg)
    if not isinstance(cfg["services"], list) or not cfg["services"]:
        raise ConfigError("services 不能为空")

    ids = set()
    ports = {int(cfg["ui"]["port"])}
    for service in cfg["services"]:
        for key in ("id", "name", "backend", "listen", "health", "release", "busy"):
            if key not in service:
                raise ConfigError(f"服务缺少字段: {key}")
        sid = str(service["id"])
        if sid in ids:
            raise ConfigError(f"服务 id 重复: {sid}")
        ids.add(sid)
        port = int(service["listen"]["port"])
        if port < 1 or port > 65535:
            raise ConfigError(f"{sid} 端口非法: {port}")
        if port in ports:
            raise ConfigError(f"端口冲突: {port}")
        ports.add(port)
        backend = str(service["backend"])
        if not backend.startswith(("http://", "https://")):
            raise ConfigError(f"{sid} 后端地址需以 http(s):// 开头")

    # devices 已被 _normalize_gpu_devices 归一；空数组 = 自动使用全部显卡
    if not isinstance(cfg["gpu"].get("devices"), list):
        raise ConfigError("gpu.devices 必须是显卡序号数组（留空表示自动使用全部显卡）")


class ConfigStore:
    def __init__(self, path: pathlib.Path | str | None = None):
        self.path = pathlib.Path(path) if path else default_config_path()
        self.data = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = json.loads(json.dumps(DEFAULT_CONFIG))
            self._write(data)
            return data
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"读取配置失败: {exc}") from exc
        for service in data["services"]:
            wake = service.setdefault("wake", {})
            wake.setdefault("command", "")
            wake.setdefault("cwd", "")
            wake.setdefault("env", {})
            wake.setdefault("readyPath", service.get("health", {}).get("path", "/"))
            wake.setdefault("timeoutSec", 90)
            if service.get("adapter") == "strata":
                section = service.get("strata")
                if not isinstance(section, dict):
                    section = {}
                    service["strata"] = section
                section.setdefault("apiKey", "")
        _validate(data)
        return data

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        _validate(data)
        self._write(data)
        self.data = data
        return data

    def service(self, sid: str) -> dict[str, Any] | None:
        return next((s for s in self.data["services"] if s["id"] == sid), None)

    def idle_seconds(self, sid: str) -> float:
        service = self.service(sid)
        override = (service or {}).get("lease", {}).get("idleReleaseSec")
        return float(override if override is not None else self.data["lease"]["idleReleaseSec"])
