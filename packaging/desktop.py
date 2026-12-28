#!/usr/bin/env python3
"""GPU Gateway 桌面启动器（Windows）。

双击桌面快捷方式后：
  1. 在后台线程启动网关（管理 API + 静态界面 + 反向代理）；
  2. 用 WebView2 打开一个原生窗口显示管理界面；
  3. 关闭窗口即停止后台网关并退出进程。

WebView2 不可用或窗口启动失败时，会自动回退为「默认浏览器打开界面 +
一个可关闭的小窗口」，关闭小窗口同样会停止网关。

开发环境直接运行：
    python packaging/desktop.py
"""

from __future__ import annotations

import asyncio
import ctypes
import html
import os
import pathlib
import shutil
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from ctypes import wintypes
from typing import Any

APP_NAME = "GPU Gateway"
APP_VERSION = "0.1.0"
WINDOW_TITLE = "GPU Gateway"
MUTEX_NAME = "GPUGatewayDesktopInstance"
WEBVIEW2_CLIENT = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

IS_FROZEN = bool(getattr(sys, "frozen", False))
REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if not IS_FROZEN:
    _backend = str(REPO_ROOT / "backend")
    if _backend not in sys.path:
        sys.path.insert(0, _backend)

from app.config import ConfigStore  # noqa: E402
from app.server import serve  # noqa: E402

LOADING_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>GPU Gateway</title>
<style>
  html, body { height: 100%; margin: 0; }
  body {
    background: #0b0f17; color: #e6edf7;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    display: flex; align-items: center; justify-content: center;
  }
  .box { text-align: center; }
  .logo {
    width: 68px; height: 68px; margin: 0 auto 22px; border-radius: 19px;
    background: linear-gradient(135deg, #4c8dff, #2563eb);
    display: flex; align-items: center; justify-content: center;
    box-shadow: 0 16px 42px rgba(37, 99, 235, .35);
  }
  .logo svg { width: 42px; height: 42px; stroke: #fff; fill: none; stroke-width: 1.6; }
  .spinner {
    width: 20px; height: 20px; margin: 20px auto 0; border-radius: 50%;
    border: 2px solid rgba(255, 255, 255, .15); border-top-color: #4c8dff;
    animation: spin .8s linear infinite;
  }
  h1 { font-size: 20px; font-weight: 600; margin: 0 0 8px; }
  p { margin: 0; color: #8b9ab0; font-size: 13px; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="box">
    <div class="logo">
      <svg viewBox="0 0 24 24"><rect x="6.5" y="6.5" width="11" height="11" rx="2.2"/>
      <path d="M9.5 2.8v3.7M14.5 2.8v3.7M9.5 17.5v3.7M14.5 17.5v3.7M2.8 9.5h3.7M2.8 14.5h3.7M17.5 9.5h3.7M17.5 14.5h3.7"/></svg>
    </div>
    <h1>GPU Gateway</h1>
    <p>正在启动网关，请稍候…</p>
    <div class="spinner"></div>
  </div>
</body>
</html>
"""


def _bundle_root() -> pathlib.Path:
    if IS_FROZEN:
        return pathlib.Path(getattr(sys, "_MEIPASS"))  # type: ignore[arg-type]
    return REPO_ROOT


def _icon_path() -> pathlib.Path:
    if IS_FROZEN:
        return _bundle_root() / "assets" / "gpu-gateway.ico"
    return REPO_ROOT / "packaging" / "assets" / "gpu-gateway.ico"


def _config_template_path() -> pathlib.Path:
    if IS_FROZEN:
        return _bundle_root() / "config.dev.json"
    return REPO_ROOT / "backend" / "config.dev.json"


def default_config_path() -> pathlib.Path:
    raw = os.environ.get("GPU_GATEWAY_CONFIG")
    if raw:
        return pathlib.Path(raw).expanduser()
    appdata = os.environ.get("APPDATA")
    base = pathlib.Path(appdata) if appdata else pathlib.Path.home() / "AppData" / "Roaming"
    return base / "gpu-gateway" / "config.json"


def default_log_path() -> pathlib.Path:
    local = os.environ.get("LOCALAPPDATA")
    base = pathlib.Path(local) if local else pathlib.Path.home() / "AppData" / "Local"
    return base / "gpu-gateway" / "desktop.log"


def default_webview_data_dir() -> pathlib.Path:
    local = os.environ.get("LOCALAPPDATA")
    base = pathlib.Path(local) if local else pathlib.Path.home() / "AppData" / "Local"
    return base / "gpu-gateway" / "WebView2"


LOG_PATH = default_log_path()


def _log(message: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    except OSError:
        pass


def _setup_logging() -> None:
    """窗口模式没有控制台，把 stdout/stderr 也写入桌面日志。"""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 2 * 1024 * 1024:
            rotated = LOG_PATH.with_name(LOG_PATH.name + ".1")
            try:
                rotated.unlink()
            except OSError:
                pass
            LOG_PATH.replace(rotated)
    except OSError:
        pass

    if IS_FROZEN and (sys.stdout is None or sys.stderr is None):
        stream = LOG_PATH.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream

    import logging

    logging.basicConfig(
        filename=str(LOG_PATH),
        level=logging.INFO,
        encoding="utf-8",
        format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    logging.getLogger("pywebview").setLevel(logging.INFO)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def _show_message(text: str, *, error: bool = False) -> None:
    if sys.platform == "win32":
        try:
            flags = 0x00000010 if error else 0x00000040  # MB_ICONERROR / MB_ICONINFORMATION
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.MessageBoxW.argtypes = [
                wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT
            ]
            user32.MessageBoxW.restype = ctypes.c_int
            user32.MessageBoxW(None, text, APP_NAME, flags)
            return
        except Exception:  # noqa: BLE001
            pass
    print(text, file=sys.stderr)


# ---------------------------------------------------------------- single instance
def _acquire_instance() -> tuple[int | None, bool]:
    """返回 (互斥体句柄, 是否已有实例在运行)。仅 Windows 有效。"""
    if sys.platform != "win32":
        return None, False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None, False
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None, True
    return int(handle), False


def _release_instance(handle: int | None) -> None:
    if handle and sys.platform == "win32":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:  # noqa: BLE001
            pass


def _focus_existing_window() -> bool:
    if sys.platform != "win32":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    for _ in range(12):
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if hwnd:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
        time.sleep(0.25)
    return False


# ---------------------------------------------------------------- config
def _ensure_first_run_config(path: pathlib.Path) -> None:
    if path.exists():
        return
    template = _config_template_path()
    if not template.exists():
        raise FileNotFoundError(f"缺少默认配置模板: {template}")
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(template, path)
    _log(f"首次运行，已生成配置: {path}（模板: {template}）")


def _ui_url(config: dict[str, Any]) -> str:
    ui = config.get("ui") or {}
    host = str(ui.get("host") or "127.0.0.1").strip()
    port = int(ui.get("port") or 9000)
    if host in ("", "0.0.0.0", "::", "localhost"):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


# ---------------------------------------------------------------- server thread
class GatewayThread(threading.Thread):
    def __init__(self, config_path: pathlib.Path):
        super().__init__(name="gpu-gateway-server", daemon=True)
        self.config_path = config_path
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop_event: asyncio.Event | None = None
        self.error: BaseException | None = None
        self._stop_requested = threading.Event()

    def run(self) -> None:
        try:
            asyncio.run(self._run())
        except BaseException as exc:  # noqa: BLE001 - 线程里必须兜住，交给主线程显示
            self.error = exc
            _log("网关线程异常退出:\n" + traceback.format_exc())

    async def _run(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.stop_event = asyncio.Event()
        if self._stop_requested.is_set():
            self.stop_event.set()
        await serve(config_path=self.config_path, stop_event=self.stop_event)

    def stop(self, timeout: float = 8.0) -> None:
        self._stop_requested.set()
        loop = self.loop
        event = self.stop_event
        if loop is not None and event is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass
        if self.is_alive():
            self.join(timeout)
        if self.is_alive():
            _log("网关线程未在超时内退出，进程将直接结束")


def _opener() -> urllib.request.OpenerDirector:
    # 本地回环请求绕过系统代理，避免代理软件把 127.0.0.1 也接管
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _wait_for_gateway(
    url: str,
    gateway: GatewayThread,
    timeout: float = 25.0,
    window: Any = None,
) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout
    opener = _opener()
    last_error = ""
    while time.monotonic() < deadline:
        if window is not None and _window_closed(window):
            return False, "窗口已关闭"
        if gateway.error is not None:
            return False, f"{type(gateway.error).__name__}: {gateway.error}"
        if not gateway.is_alive():
            return False, "网关进程已退出"
        try:
            with opener.open(f"{url}/api/state", timeout=1.0) as response:
                if 200 <= response.status < 300:
                    return True, ""
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.15)
    detail = f"等待管理界面响应超时（{url}）"
    if last_error:
        detail += f"\n最后错误：{last_error}"
    return False, detail


def _window_closed(window: Any) -> bool:
    try:
        events = getattr(window, "events", None)
        closed = getattr(events, "closed", None)
        return bool(closed and closed.is_set())
    except Exception:  # noqa: BLE001
        return False


def _error_page(detail: str, config_path: pathlib.Path) -> str:
    safe = html.escape(detail)
    safe_cfg = html.escape(str(config_path))
    safe_log = html.escape(str(LOG_PATH))
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>GPU Gateway 启动失败</title>
<style>
  html, body {{ height: 100%; margin: 0; }}
  body {{ background:#0b0f17; color:#e6edf7; font-family:"Segoe UI","Microsoft YaHei UI",sans-serif;
         display:flex; align-items:center; justify-content:center; }}
  .box {{ max-width:720px; padding:32px; }}
  h1 {{ font-size:22px; margin:0 0 14px; color:#f87171; }}
  pre {{ background:#111827; border:1px solid #1f2937; border-radius:10px; padding:14px;
         white-space:pre-wrap; word-break:break-word; color:#cbd5e1; font-size:13px; }}
  p {{ color:#8b9ab0; font-size:13px; line-height:1.7; }}
  code {{ color:#93c5fd; }}
</style></head>
<body><div class="box">
  <h1>GPU Gateway 启动失败</h1>
  <pre>{safe}</pre>
  <p>常见原因：管理界面端口被占用，或配置文件格式错误。<br>
  配置文件：<code>{safe_cfg}</code><br>
  日志文件：<code>{safe_log}</code></p>
  <p>修改配置或释放端口后，重新双击桌面快捷方式。关闭此窗口将退出应用。</p>
</div></body></html>"""


# ---------------------------------------------------------------- webview2
def _webview2_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
    except ImportError:
        return False
    subkeys = [
        rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT}",
        rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT}",
    ]
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in subkeys:
            try:
                with winreg.OpenKey(root, subkey) as key:
                    version, _ = winreg.QueryValueEx(key, "pv")
            except OSError:
                continue
            if version and str(version) != "0.0.0.0":
                return True
    return False


def _run_webview(url: str, gateway: GatewayThread, config_path: pathlib.Path) -> None:
    import webview

    storage = default_webview_data_dir()
    storage.mkdir(parents=True, exist_ok=True)
    icon = _icon_path()
    _log("创建 WebView2 窗口...")

    width, height, x, y, min_size = _window_geometry(webview)
    window = webview.create_window(
        WINDOW_TITLE,
        html=LOADING_HTML,
        width=width,
        height=height,
        x=x,
        y=y,
        min_size=min_size,
        background_color="#0b0f17",
        text_select=True,
    )

    def on_started(win: Any) -> None:
        _log("窗口已显示，等待网关就绪...")
        ready, detail = _wait_for_gateway(url, gateway, timeout=25.0, window=win)
        if _window_closed(win):
            return
        if ready:
            _log(f"网关已就绪，加载管理界面: {url}")
            try:
                win.load_url(url)
                _log(f"管理界面已加载: {url}")
                return
            except Exception as exc:  # noqa: BLE001
                detail = f"加载管理界面失败：{exc!r}"
                _log(detail)
        _log(f"启动失败: {detail}")
        try:
            win.load_html(_error_page(detail, config_path))
        except Exception:  # noqa: BLE001
            _log("无法在窗口内显示错误页:\n" + traceback.format_exc())

    webview.start(
        func=on_started,
        args=(window,),
        gui="edgechromium",
        debug=False,
        private_mode=False,
        storage_path=str(storage),
        icon=str(icon) if icon.exists() else None,
    )


def _window_geometry(webview: Any) -> tuple[int, int, int | None, int | None, tuple[int, int]]:
    """按当前主屏工作区（逻辑像素）计算窗口大小和位置，避免高 DPI 下窗口超出屏幕。"""
    default_width, default_height = 1280, 860
    try:
        screens = webview.screens
        if not screens:
            return default_width, default_height, None, None, (800, 560)
        screen = screens[0]
        frame = getattr(screen, "frame", None)
        work_x = int(getattr(frame, "X", screen.x))
        work_y = int(getattr(frame, "Y", screen.y))
        work_width = int(getattr(frame, "Width", screen.width))
        work_height = int(getattr(frame, "Height", screen.height))
        width = min(default_width, max(800, work_width - 96))
        height = min(default_height, max(560, work_height - 96))
        x = work_x + (work_width - width) // 2
        y = work_y + (work_height - height) // 2
        return width, height, x, y, (800, 560)
    except Exception:  # noqa: BLE001
        _log("计算窗口位置失败，使用默认尺寸:\n" + traceback.format_exc())
        return default_width, default_height, None, None, (800, 560)


# ---------------------------------------------------------------- browser fallback
def _run_browser_fallback(url: str, config_path: pathlib.Path) -> None:
    """WebView2 不可用时的降级方案：浏览器 + 一个负责退出网关的小窗口。"""
    _log("使用浏览器回退模式")
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        _log("打开默认浏览器失败:\n" + traceback.format_exc())

    try:
        import tkinter as tk

        root = tk.Tk()
        root.title(APP_NAME)
        root.resizable(False, False)
        root.configure(bg="#0b0f17")
        root.geometry("460x240")
        try:
            root.iconbitmap(default=str(_icon_path()))
        except Exception:  # noqa: BLE001
            pass

        def open_ui() -> None:
            webbrowser.open(url)

        tk.Label(
            root, text="GPU Gateway 正在运行", bg="#0b0f17", fg="#e6edf7",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(pady=(28, 10))
        tk.Label(
            root,
            text="管理界面已在浏览器中打开。\n关闭此窗口将停止网关并退出应用。",
            bg="#0b0f17", fg="#9fb0c7", font=("Microsoft YaHei UI", 10),
            justify="center",
        ).pack(pady=(0, 8))
        tk.Label(
            root, text=url, bg="#0b0f17", fg="#6b8fd6",
            font=("Consolas", 9),
        ).pack(pady=(0, 14))

        row = tk.Frame(root, bg="#0b0f17")
        row.pack()
        tk.Button(
            row, text="打开管理界面", width=16, command=open_ui,
            font=("Microsoft YaHei UI", 10),
        ).pack(side="left", padx=8)
        tk.Button(
            row, text="退出网关", width=16, command=root.destroy,
            font=("Microsoft YaHei UI", 10),
        ).pack(side="left", padx=8)
        root.protocol("WM_DELETE_WINDOW", root.destroy)
        root.mainloop()
        return
    except Exception:  # noqa: BLE001 - 没有 tkinter 时用系统消息框守住后台进程
        _log("Tk 控制窗口不可用，改用系统消息框:\n" + traceback.format_exc())

    _show_message(
        "GPU Gateway 正在运行。\n\n"
        f"管理界面：{url}\n"
        f"配置文件：{config_path}\n\n"
        "点击“确定”将停止网关并退出应用。",
        error=False,
    )


# ---------------------------------------------------------------- main
def main() -> int:
    _setup_logging()
    _log(f"===== {APP_NAME} {APP_VERSION} 启动 (frozen={IS_FROZEN}) =====")

    handle, already_running = _acquire_instance()
    if already_running:
        _log("检测到已有实例，尝试切换到现有窗口")
        _focus_existing_window()
        return 0

    gateway: GatewayThread | None = None
    try:
        config_path = default_config_path()
        _ensure_first_run_config(config_path)
        try:
            store = ConfigStore(config_path)
        except Exception as exc:  # noqa: BLE001
            detail = f"配置读取失败：{exc}"
            _log(detail + "\n" + traceback.format_exc())
            _show_message(
                f"{detail}\n\n配置文件：{config_path}\n日志文件：{LOG_PATH}",
                error=True,
            )
            return 1

        url = _ui_url(store.data)
        _log(f"配置文件: {config_path}；管理界面: {url}")

        gateway = GatewayThread(config_path)
        gateway.start()

        force_browser = os.environ.get("GPU_GATEWAY_FORCE_BROWSER", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        if _webview2_available() and not force_browser:
            try:
                _run_webview(url, gateway, config_path)
                _log("窗口已关闭，正在停止网关")
                gateway.stop()
                _log("已退出")
                return 0
            except Exception:  # noqa: BLE001
                _log("WebView2 窗口不可用，回退到浏览器模式:\n" + traceback.format_exc())
        else:
            _log("WebView2 不可用或已强制浏览器模式，使用浏览器模式")

        ready, detail = _wait_for_gateway(url, gateway, timeout=25.0)
        if not ready:
            detail = f"{detail}\n\n配置文件：{config_path}\n日志文件：{LOG_PATH}"
            _show_message(f"GPU Gateway 启动失败：\n\n{detail}", error=True)
            return 1

        _run_browser_fallback(url, config_path)
        _log("回退窗口已关闭，正在停止网关")
        gateway.stop()
        _log("已退出")
        return 0
    except Exception as exc:  # noqa: BLE001
        _log("启动器异常:\n" + traceback.format_exc())
        _show_message(
            f"GPU Gateway 启动失败：\n{type(exc).__name__}: {exc}\n\n日志文件：{LOG_PATH}",
            error=True,
        )
        return 1
    finally:
        if gateway is not None and gateway.is_alive():
            gateway.stop(timeout=5.0)
        _release_instance(handle)


if __name__ == "__main__":
    sys.exit(main())
