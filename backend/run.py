#!/usr/bin/env python3
"""GPU Gateway 入口。

    python run.py [--config PATH] [--log PATH]

--config 等价于环境变量 GPU_GATEWAY_CONFIG；--log 把 stdout/stderr 追加写到文件，
用于没有控制台的场景（Windows 的 pythonw.exe、计划任务）。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GPU Gateway")
    parser.add_argument("--config", help="配置文件路径（覆盖 GPU_GATEWAY_CONFIG）")
    parser.add_argument("--log", help="把输出追加到这个文件")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.config:
        os.environ["GPU_GATEWAY_CONFIG"] = args.config
    if args.log:
        stream = open(args.log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = stream

    from app.server import serve  # noqa: E402

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
