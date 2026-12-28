#!/usr/bin/env python3
"""启动脚本（gateway.sh / gateway.ps1）用的环境检查，只用标准库。

    python bootstrap.py deps [requirements]  检查 requirements.txt 是否满足
    python bootstrap.py ports <config>       检查管理界面与代理端口是否被占用
    python bootstrap.py dev-config <path>    生成 dev 配置

每行一条结果，第一个字段是状态，脚本按空格切分解析：
    deps   OK <包> <版本> | MISSING <包> <要求> | OLD <包> <版本> <要求>      退出码 0 / 3
    ports  FREE <名称> <host> <port> | BUSY <名称> <host> <port> <说明>      退出码 0 / 4
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# dev 配置：真实服务端口 -> 网关代理端口，不接管真实服务端口
DEV_ENDPOINTS = {
    "ollama": ("http://127.0.0.1:11434", 11435),
    "comfyui": ("http://127.0.0.1:8188", 8189),
    "strata": ("http://127.0.0.1:18500", 18501),
}


# ---------------------------------------------------------------- deps
def _requirement_class():
    try:
        from packaging.requirements import Requirement
    except ImportError:
        try:  # pip 自带一份 packaging，venv 里总是有
            from pip._vendor.packaging.requirements import Requirement
        except ImportError:
            return None
    return Requirement


def _platform_marker_ok(marker: str) -> bool:
    """没有 packaging 时的兜底：只认 requirements.txt 里用到的 sys_platform ==/!= 写法。"""
    match = re.search(r"sys_platform\s*(==|!=)\s*['\"]([^'\"]+)['\"]", marker)
    if not match:
        return True
    same = sys.platform == match.group(2)
    return same if match.group(1) == "==" else not same


def cmd_deps(requirements: str | None = None) -> int:
    from importlib import metadata

    requirement = _requirement_class()
    path = Path(requirements) if requirements else HERE / "requirements.txt"
    bad = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if requirement is not None:
            req = requirement(line)
            if req.marker is not None and not req.marker.evaluate():
                continue
            name, spec = req.name, str(req.specifier)
        else:
            req = None
            body, _, marker = line.partition(";")
            if marker and not _platform_marker_ok(marker):
                continue
            name, spec = re.match(r"[A-Za-z0-9_.\-]+", body.strip()).group(0), ""

        try:
            version = metadata.version(name)
        except metadata.PackageNotFoundError:
            print(f"MISSING {name} {spec}".rstrip())
            bad += 1
            continue
        if req is not None and spec and not req.specifier.contains(version, prereleases=True):
            print(f"OLD {name} {version} {spec}")
            bad += 1
            continue
        print(f"OK {name} {version}")
    return 3 if bad else 0


# ---------------------------------------------------------------- ports
def _load_config(path: str) -> dict:
    target = Path(path)
    if target.exists():
        return json.loads(target.read_text(encoding="utf-8"))
    sys.path.insert(0, str(HERE))
    from app.config import DEFAULT_CONFIG  # 生产配置首次启动前还不存在，按默认值检查

    return DEFAULT_CONFIG


def _targets(cfg: dict):
    ui = cfg.get("ui") or {}
    yield "ui", ui.get("host") or "127.0.0.1", int(ui.get("port", 9000))
    for service in cfg.get("services") or []:
        if service.get("enabled", True):
            listen = service.get("listen") or {}
            yield service["id"], listen.get("host") or "0.0.0.0", int(listen["port"])


def _listeners() -> dict[int, str]:
    """端口 -> 占用进程说明。没有 psutil（Linux 默认不装）时返回空，只靠 bind 判断。"""
    try:
        import psutil
    except ImportError:
        return {}
    owners: dict[int, str] = {}
    try:
        connections = psutil.net_connections(kind="tcp")
    except Exception:  # noqa: BLE001 - macOS / 非 root 可能拒绝
        return {}
    for conn in connections:
        if conn.status != psutil.CONN_LISTEN or not conn.laddr:
            continue
        name = ""
        if conn.pid:
            try:
                name = psutil.Process(conn.pid).name()
            except Exception:  # noqa: BLE001
                pass
        owners.setdefault(conn.laddr.port, f"pid={conn.pid or '?'} {name}".strip())
    return owners


def _bind_error(host: str, port: int) -> str | None:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        # 和 aiohttp 保持一致：Unix 上开 SO_REUSEADDR，避免 TIME_WAIT 误报；
        # Windows 上这个选项允许抢占端口，不能开
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return None
    except OSError as exc:
        return exc.strerror or str(exc)
    finally:
        sock.close()


def cmd_ports(config_path: str) -> int:
    cfg = _load_config(config_path)
    owners = _listeners()
    busy = 0
    for name, host, port in _targets(cfg):
        error = _bind_error(host, port)
        detail = (owners.get(port) or error) if error else None
        if detail:
            print(f"BUSY {name} {host} {port} {detail}")
            busy += 1
        else:
            print(f"FREE {name} {host} {port}")
    return 4 if busy else 0


# ---------------------------------------------------------------- dev config
def cmd_dev_config(path: str) -> int:
    sys.path.insert(0, str(HERE))
    from app.config import DEFAULT_CONFIG

    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    cfg["ui"] = {"host": "127.0.0.1", "port": 9000, "authToken": ""}
    for service in cfg["services"]:
        backend, port = DEV_ENDPOINTS.get(
            service["id"], (service["backend"], service["listen"]["port"])
        )
        service["listen"] = {"host": "127.0.0.1", "port": port}
        service["backend"] = backend
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str]) -> int:
    command, rest = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    if command == "deps":
        return cmd_deps(rest[0] if rest else None)
    if command == "ports" and rest:
        return cmd_ports(rest[0])
    if command == "dev-config" and rest:
        return cmd_dev_config(rest[0])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
