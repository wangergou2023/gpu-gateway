# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：生成 dist/GPUGateway/GPUGateway.exe。"""

from pathlib import Path

root = Path(SPECPATH).resolve().parent
backend = root / "backend"
frontend_dist = root / "frontend" / "dist"
icon = root / "packaging" / "assets" / "gpu-gateway.ico"
config_template = backend / "config.dev.json"
version_file = root / "packaging" / "version_info.txt"

for required in (frontend_dist / "index.html", icon, config_template, version_file):
    if not required.exists():
        raise SystemExit(f"缺少打包所需文件: {required}")

datas = [
    (str(frontend_dist), "frontend/dist"),
    (str(config_template), "."),
    (str(icon), "assets"),
]

hiddenimports = [
    "app.clients",
    "app.config",
    "app.events",
    "app.gpu",
    "app.lease",
    "app.proxy",
    "app.runtime",
    "app.server",
    "app.sysinfo",
    "aiohttp",
    "psutil",
    "tkinter",
    "tkinter.ttk",
]

a = Analysis(
    [str(root / "packaging" / "desktop.py")],
    pathex=[str(backend), str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GPUGateway",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon),
    version=str(version_file),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GPUGateway",
)
