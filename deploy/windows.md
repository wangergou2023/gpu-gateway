# GPU Gateway — Windows 部署指南

## 普通用户：安装桌面版（推荐）

如果只是自己在这台电脑上使用，直接运行构建好的 `GPU-Gateway-Setup-0.1.0.exe` 安装即可：

- 默认安装到 `%LOCALAPPDATA%\Programs\GPU Gateway`，无需管理员权限；
- 自动创建桌面快捷方式和开始菜单入口，安装向导最后一页可勾选“运行 GPU Gateway”；
- 双击桌面快捷方式打开原生窗口，关闭窗口即停止网关并退出，不占用端口；
- 配置保存在 `%APPDATA%\gpu-gateway\config.json`，日志在 `%LOCALAPPDATA%\gpu-gateway\desktop.log`；
- 卸载在 Windows“设置 → 应用”中完成，用户配置默认保留。

首次启动监听 `0.0.0.0` 时 Windows 防火墙会询问是否允许访问；局域网其他设备需要访问 `11435/8189` 代理端口时请勾选允许，仅本机使用可以拒绝（或把配置中的监听地址改为 `127.0.0.1`）。

桌面版的构建方法、产物位置、降级行为和常见问题见 [../packaging/README.md](../packaging/README.md)。下面内容是面向开发者的源码运行和长期后台服务部署方式。

---

## 前提条件

| 项目 | 要求 |
|------|------|
| Python | 3.9+，安装时勾选 Add to PATH；可用 `winget install Python.Python.3.12` 安装 |
| NVIDIA 驱动 | GPU 调度需要可用的 `nvidia-smi` |
| PowerShell | 5.1+（Windows 10/11 内置） |
| Node.js | 18+，仅构建前端时需要；推荐 `winget install OpenJS.NodeJS.LTS` |

## 双击启动

双击项目根目录的 `gateway.cmd`。首次启动会创建 `backend\.venv` 并安装 Python 依赖；如果前端 `dist/index.html` 不存在且已安装 Node.js，会自动安装前端依赖并以 `VITE_API_MODE=http` 构建。窗口会保留启动结果，按任意键关闭窗口不会停止后台网关。

管理界面：<http://127.0.0.1:9000>。首次生成的 dev 配置将代理绑定到 `127.0.0.1:11435/8189/18501`，连接真实服务的 `127.0.0.1:11434/8188/18500`，不接管原端口。

```powershell
cd ~\gpu-gateway
.\gateway.cmd check           # 检查依赖与端口，不启动网关
.\gateway.cmd start           # dist 不存在时自动构建
.\gateway.cmd status
.\gateway.cmd logs            # Ctrl+C 退出日志跟踪
.\gateway.cmd stop
.\gateway.cmd restart
.\gateway.cmd start -Build    # 强制构建；已运行时构建成功后重启
.\gateway.cmd start -Prod     # %APPDATA%\gpu-gateway\config.json
```

命令也可直接通过 `gateway.ps1` 调用。`gateway.cmd` 使用进程级执行策略参数，避免系统策略拦截脚本；构建调用 `npm.cmd`，避免 `npm.ps1` 被执行策略拦截。

缺少 Python 包、版本不满足或端口被占用会阻止启动并给出修复命令。缺少前端且未安装 Node.js 时只警告，管理界面返回 503；安装 Node.js 后再次启动即可自动构建。`nvidia-smi` 不可用时管理界面仍可启动，但无法完成显存安全校验。

## Python 环境

默认自动使用或创建 `backend\.venv`。已有环境缺包时，按检查结果运行：

```powershell
.\backend\.venv\Scripts\python.exe -m pip install --upgrade -r .\backend\requirements.txt
```

也可指定已有解释器，跳过自动创建 venv：

```powershell
$env:GPU_GATEWAY_PYTHON = 'C:\Python312\python.exe'
.\gateway.cmd start
```

## 生产拓扑

将 Ollama、ComfyUI 和 Strata 绑定到 `127.0.0.1` 的内部端口，网关对外监听服务惯例端口。

Ollama 默认监听本机 `11434`。在运行 Ollama 的用户环境中设置 `OLLAMA_HOST=127.0.0.1:21434`，退出托盘中的 Ollama 后重新打开，使环境变量生效。

ComfyUI 使用 `--listen 127.0.0.1 --port 18188` 启动。

Strata 通过 profile 的端口监听（桌面端当前为 `18500`，Terminal 默认 `8080`）；生产配置默认连接
`http://127.0.0.1:18500`，网关对外监听 `8080`。启用 API Key 时在服务配置页填入 Strata API Key
（或设置环境变量 `STRATA_API_KEY`），网关需要它读取 `/v1/status` 并调用 `/unload`。

生产配置默认连接 `http://127.0.0.1:21434`、`http://127.0.0.1:18188` 和 `http://127.0.0.1:18500`。首次部署检查配置中的监听地址、端口和后端地址，避免代理指向自身。

## 登录自启（任务计划程序）

先手动完成依赖安装、前端构建和 `-Prod` 启动验证，再创建计划任务。

1. 打开任务计划程序，创建任务，选择运行网关的用户账号。
2. 触发器选择该用户登录时；账号决定 `%APPDATA%` 和可见的服务环境。
3. 操作程序填 `powershell.exe`，参数如下（替换项目路径）：

   ```text
   -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "C:\Users\YourName\gpu-gateway\gateway.ps1" start -Prod -Foreground
   ```

4. 起始目录填项目根目录，取消任务运行时限，并设置已有实例运行时不启动新实例。

前台参数让任务计划程序直接跟踪网关进程。是否需要最高权限由服务启动命令和部署权限决定。

## 服务配置页的启动示例

Ollama Windows 安装版通常是托盘应用，不默认注册为 Windows 服务。确认 `ollama.exe` 在 PATH 中，或换成实际安装路径：

```text
powershell -NoProfile -Command "Start-Process ollama -ArgumentList 'serve' -WindowStyle Hidden"
```

ComfyUI 示例（将 `python` 换成 ComfyUI 自己环境的解释器路径）：

```text
powershell -NoProfile -Command "Start-Process python -ArgumentList 'main.py','--listen','127.0.0.1','--port','18188' -WorkingDirectory 'C:\ComfyUI' -WindowStyle Hidden"
```

Strata 示例（Terminal/桌面端安装路径，`app-1` 换成实际保存的 profile ID）：

```text
"%LOCALAPPDATA%\Programs\Strata\control\bin\strata.cmd" runtime start --profile app-1
```

启动命令需要后台运行并立即返回。网关服务的 `wake.env` 可以设置该进程继承的环境变量，包括 `OLLAMA_HOST`。

## 停止服务

优先使用 Ollama / ComfyUI / Strata 的 API 释放模式（Strata 内置释放为 `POST /unload`）。使用 Shell 停止模式时，仅结束目标服务的具体 PID：

```text
taskkill /PID <目标服务PID> /T /F
```

不要按 `python.exe` 镜像名停止进程，否则会同时结束网关和其他 Python 应用。PID 会随重启变化，固定脚本应通过明确的服务进程信息查找目标。

## GPU 与日志

`nvidia-smi` 需要 NVIDIA 驱动。若未加入 PATH，网关会尝试以下位置：

```text
C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe
C:\Windows\System32\nvidia-smi.exe
```

验证命令：

```powershell
nvidia-smi --query-gpu=index,name,memory.used --format=csv,noheader,nounits
```

Windows WDDM 驱动可能将按进程的显存占用返回为 `[N/A]`，此时按服务归因显示 0；GPU 总显存采样仍可用。实际可见数据取决于驱动和 GPU。

后台运行日志保存在 `backend\.gateway.log`，使用 `gateway.cmd logs` 跟踪。服务命令通过 `cmd.exe` 执行，含空格的路径需要正确引用。
