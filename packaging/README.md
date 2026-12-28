# GPU Gateway — Windows 桌面安装包

把后端、前端和桌面外壳打成一个 Windows 安装包：安装后桌面出现 **GPU Gateway** 快捷方式，双击打开原生窗口，关闭窗口即停止网关并退出应用，不需要常驻后台，也不需要用户自己装 Python / Node.js。

> 目标系统：Windows 10 / 11 x64。打包机需要 64 位 Python 3.10+、Node.js 18+ 和网络（首次下载构建依赖）。

## 一键构建

在项目根目录执行（任选其一）：

```powershell
# 推荐：双击 packaging\build_installer.cmd，或在终端执行
.\packaging\build_installer.cmd

# 等价于绕过执行策略直接跑 PowerShell 脚本
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1
```

常用参数：

```powershell
# 复用已有 frontend\dist，只重新打包 exe + 安装包
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 -SkipFrontend

# 只生成 dist\GPUGateway\GPUGateway.exe，不制作安装包
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 -SkipInstaller

# 复用已有 exe，只重新编译安装包（修改 installer.iss 后）
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 -SkipFrontend -SkipPyInstaller
```

构建产物（`dist/` 已在 `.gitignore` 中）：

```text
dist\GPUGateway\GPUGateway.exe                       桌面程序（PyInstaller onedir）
dist\installer\GPU-Gateway-Setup-0.1.0.exe           给用户安装的 exe 安装包
```

构建脚本会自动完成：

1. `npm ci`（缺少 `node_modules` 时）并以 `VITE_API_MODE=http` 构建前端；
2. 在 `.build\venv` 创建构建用 Python 环境（`pyinstaller`、`pywebview`、`pillow` + 后端依赖）；
3. 生成多尺寸图标，运行 PyInstaller（`.build\pyinstaller.log` 为完整日志）；
4. 首次自动下载 Inno Setup 6.7.4 到 `.build\tools\InnoSetup6`（仅当前用户静默安装，不污染系统）；
5. 首次下载 WebView2 安装引导程序到 `.build\redist`，随安装包携带，目标机器缺少 WebView2 时自动补装；
6. 用 Inno Setup 编译安装包，版本号取自 `frontend\package.json`。

## 安装与使用

1. 双击 `dist\installer\GPU-Gateway-Setup-0.1.0.exe`，按向导安装（默认当前用户，不需要管理员权限）。
2. 安装完成后桌面出现 **GPU Gateway** 快捷方式，开始菜单也有入口；安装向导最后一页可以勾选“运行 GPU Gateway”。
3. 双击桌面快捷方式：
   - 原生窗口（WebView2）打开管理界面，同时网关在后台开始监听；
   - 窗口加载时先显示启动画面，网关就绪后自动进入界面；
   - 再次双击快捷方式不会启动第二个实例，而是把已有窗口切到前台。
4. 关闭窗口即停止管理界面、反向代理和轮询任务，进程完全退出，**不会继续占用 9000 / 11435 / 8189 端口**。需要时再双击快捷方式即可。
5. 卸载：Windows“设置 → 应用 → 已安装的应用 → GPU Gateway → 卸载”，或开始菜单里的“卸载 GPU Gateway”。

> 安装包未做代码签名，复制到其他电脑首次运行时 Windows SmartScreen 可能提示“未知发布者”，选择“更多信息 → 仍要运行”即可。企业分发请自行签名。

## 数据放在哪里

| 内容 | 路径 |
|------|------|
| 配置文件 | `%APPDATA%\gpu-gateway\config.json` |
| 桌面程序日志 | `%LOCALAPPDATA%\gpu-gateway\desktop.log` |
| WebView2 缓存 | `%LOCALAPPDATA%\gpu-gateway\WebView2\` |
| 程序安装目录 | `%LOCALAPPDATA%\Programs\GPU Gateway\` |

- 首次运行且配置文件不存在时，会从安装包内置的 `config.dev.json` 复制一份到 `%APPDATA%\gpu-gateway\config.json`：管理界面监听 `0.0.0.0:9000`，Ollama 代理 `11435 → 11434`，ComfyUI 代理 `8189 → 8188`，不改动真实服务。
- 首次启动监听 `0.0.0.0` 时 Windows 防火墙可能弹出“Windows 安全中心警报”：需要局域网其他设备访问代理端口时请勾选允许（至少允许专用网络）；只在本机使用可拒绝，或把配置里的监听地址改成 `127.0.0.1`。管理界面 Token 尚未校验，若把 `ui.host` 暴露到局域网请注意访问控制。
- 已有 `%APPDATA%\gpu-gateway\config.json` 时直接沿用（和 `gateway.ps1 start -Prod` 共用同一份配置）。
- 卸载程序会保留 `%APPDATA%\gpu-gateway` 和 `%LOCALAPPDATA%\gpu-gateway` 下的配置/日志，避免误删；需要彻底清理时手动删除这两个目录。
- 在界面里修改配置后重启应用生效（保存配置时网关会热重绑代理端口，管理界面监听地址变更需要重启）。

## 桌面应用行为与降级

- **WebView2 窗口**：正常情况下用 Edge WebView2 显示内置界面，标题栏为“GPU Gateway”。安装包检测到目标机器缺少 WebView2 Runtime 时会静默运行官方引导程序补装。
- **浏览器降级**：如果 WebView2 不可用或窗口初始化失败，应用自动改用默认浏览器打开 `http://127.0.0.1:9000`，并显示一个小控制窗口；关闭控制窗口同样会停止网关。
- **强制浏览器模式（排查用）**：设置环境变量 `GPU_GATEWAY_FORCE_BROWSER=1` 后启动，可跳过 WebView2 直接验证降级路径。
- **启动失败提示**：管理界面端口被占用、配置文件损坏等错误会在窗口内显示错误页并给出配置/日志路径，关闭窗口即退出。
- **代理端口失败不阻塞界面**：Ollama / ComfyUI 代理端口被占用只记入事件日志，管理界面仍可打开。
- **单实例**：用 Windows 命名互斥体 `GPUGatewayDesktopInstance` 防止重复启动；安装/卸载时也会检测该互斥体，应用正在运行时提示先关闭。

## 目录说明

```text
packaging/
  desktop.py                 桌面启动器（后台线程运行网关 + WebView2 窗口 + 浏览器降级）
  gpu_gateway.spec           PyInstaller 打包配置
  installer.iss              Inno Setup 安装包脚本
  build_installer.ps1        一键构建脚本
  build_installer.cmd        双击入口（绕过 PowerShell 执行策略）
  make_icon.py               由前端 logo 生成多尺寸 .ico / .png
  requirements-build.txt     构建依赖（不含后端依赖，后端依赖读取 backend/requirements.txt）
  version_info.txt           由构建脚本按 package.json 版本生成，供 exe 文件属性使用
  assets/gpu-gateway.ico     exe / 安装包 / 窗口图标
  assets/gpu-gateway.png     图标预览
  lang/ChineseSimplified.isl 安装向导简体中文语言包（来自 Inno Setup 上游）
```

## 常见问题

- **PyInstaller 构建失败**：查看 `.build\pyinstaller.log` 末尾。最常见是 `frontend\dist\index.html` 不存在（去掉 `-SkipFrontend` 重新构建），或构建虚拟环境依赖不完整（删除 `.build\venv` 后重跑脚本）。
- **Inno Setup 下载失败**：手动安装 [Inno Setup 6](https://jrsoftware.org/isdl.php)，或设置环境变量 `INNO_SETUP_ISCC` 指向已有的 `ISCC.exe`，再执行构建。
- **不想在构建时下载 WebView2 引导程序**：可以预先放置 `.build\redist\MicrosoftEdgeWebview2Setup.exe`；若下载失败脚本仍会继续，安装包不包含引导程序，目标机器缺 WebView2 时走浏览器降级。
- **双击没反应 / 已有实例**：查看 `%LOCALAPPDATA%\gpu-gateway\desktop.log`；确认没有残留的 `GPUGateway.exe` 进程，或先结束该进程再启动。
- **端口被占用**：修改 `%APPDATA%\gpu-gateway\config.json` 中的 `ui.port` / `services[].listen.port` 后重启应用；如果只是 Ollama / ComfyUI 代理端口冲突，管理界面仍能打开，可在“服务配置”页修改转发端口。
- **安装包在别的电脑能否离线安装**：安装包已包含 Python 运行时、后端、前端和 WebView2 引导程序，正常安装不需要联网；若目标机器既没有 WebView2 运行时也无法联网补装，应用会自动回退到默认浏览器。
- **关闭应用后局域网请求失败**：这是预期行为，关闭窗口即停止代理；需要持续对外提供服务时请使用 `gateway.ps1` / systemd 部署方式。
