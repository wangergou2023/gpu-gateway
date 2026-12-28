# GPU Gateway

把 Ollama、ComfyUI 和 Strata 收敛到同一个入口、共用一台 GPU 的互斥网关。局域网用户只访问网关暴露的端口，谁在跑、谁在等、什么时候切换，全部由网关调度。

**支持 Linux 和 Windows（含 WSL 和原生 Windows）。**

## 目录

```
gateway.sh   启停脚本（Linux / WSL）
gateway.ps1  启停脚本（Windows PowerShell）
backend/     aiohttp 后端：租约、反代、释放、状态 API
frontend/    前端（Vue 3 + TS + Vite）
deploy/      部署示例（systemd、Windows 任务计划程序指南）
tools/       场景验证脚本（模拟后端的指令流程）
docs/        指令实测记录与后端指令清单
packaging/   Windows 桌面安装包构建（PyInstaller + Inno Setup）
mockup/      最早的静态设计原型，仅作参考
```

## 当前进度

- [x] 方案与配置模型设计
- [x] 前端 UI（四个页面、完整交互、mock 数据层）
- [x] 后端依赖指令实测（健康检查 / 忙碌判定 / 释放 / 任务状态）
- [x] 场景验证（等待、强制中断、清队列、显存校验，13 项全过）
- [x] 后端 MVP：租约调度、双端口反代（含 WebSocket）、释放与显存确认
- [x] Windows 跨平台支持（进程归因、配置路径、启停脚本）
- [x] 新增 Strata 适配器（`/health`、`/v1/status`、`POST /unload`，支持 API Key）
- [x] Windows 桌面安装包：桌面快捷方式、原生窗口、关闭即停止网关
- [ ] 部署：systemd、后端绑定 127.0.0.1、端口接管
- [ ] 增强：UI Token、唤醒实测、prompt_id 精确跟踪

## 跑起来

### Linux / WSL

```bash
cd ~/gpu-gateway
./gateway.sh start
```

打开 <http://127.0.0.1:9000>。dev 配置把代理放在 `11435/8189/18501`（配置里默认只绑本机，服务配置页可改成 `0.0.0.0` 对外开放），真实服务仍在 11434/8188/18500，不需要改任何系统配置。

```bash
./gateway.sh status          # 进程、端口、租约、显存
./gateway.sh logs            # 跟踪日志
./gateway.sh stop
./gateway.sh restart
./gateway.sh start --build   # 先按 http 模式构建前端再启动
./gateway.sh start --prod    # 生产配置（~/.config/gpu-gateway/config.json）
```

### 开机自启（Linux，用户级 systemd，不需要 sudo）

```bash
mkdir -p ~/.config/systemd/user
cp deploy/gpu-gateway.user.service ~/.config/systemd/user/gpu-gateway.service
loginctl enable-linger "$USER"        # 关键：不登录也随开机启动
systemctl --user daemon-reload
systemctl --user enable --now gpu-gateway
```

装好之后 `./gateway.sh start|stop|restart` 会自动转交给 `systemctl --user`，不会起第二个进程抢端口；也可以直接用 `systemctl --user status gpu-gateway` 看状态。

> 需要系统级（开机即起、与登录无关）时用 `deploy/gpu-gateway.service`，把 `YOUR_USER` 换成实际用户名后 `sudo cp` 到 `/etc/systemd/system/`。

### Windows（PowerShell）

```powershell
cd ~\gpu-gateway
.\gateway.cmd start
```

也可直接双击 `gateway.cmd`：窗口会保留输出，前端未构建且已安装 Node.js 时自动安装依赖并构建。首次启动自动创建 Python venv；缺少依赖会给出安装方法。`gateway.cmd check` 可单独检查环境，`gateway.cmd start -Build` 可强制重新构建。

```powershell
.\gateway.ps1 status
.\gateway.ps1 logs
.\gateway.ps1 stop
.\gateway.ps1 restart
.\gateway.ps1 start -prod    # 生产配置（%APPDATA%\gpu-gateway\config.json）
```

详细步骤与服务配置示例见 [deploy/windows.md](deploy/windows.md)。

### Windows 桌面安装包（双击快捷方式使用）

不需要用户自己安装 Python / Node.js：打包后生成一个 exe 安装包，安装完成会在桌面创建 **GPU Gateway** 快捷方式。双击打开原生窗口，关闭窗口即停止网关并退出应用。

```powershell
# 在项目根目录构建（需要 64 位 Python 3.10+、Node.js 18+）
.\packaging\build_installer.cmd

# 产物
dist\installer\GPU-Gateway-Setup-0.1.0.exe
```

安装包默认当前用户安装（无需管理员权限），包含程序本体、前端静态资源与 WebView2 引导程序；首次运行会把内置的 dev 配置复制到 `%APPDATA%\gpu-gateway\config.json`（Ollama/ComfyUI 代理端口 `11435/8189`，真实服务仍在 `11434/8188`）。关闭窗口会停止管理界面、反向代理和后台轮询，不占用端口；再次双击快捷方式即可重新打开。详细说明见 [packaging/README.md](packaging/README.md)。

### 纯前端开发（mock 数据）

```bash
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173
```

### 生产

见 [backend/README.md](backend/README.md)：把后端挪到内部端口（Ollama `21434`、ComfyUI `18188`、Strata 默认配置为 `18500`），网关对外监听标准端口（`11434/8188/8080`），再安装为系统服务（Linux: `deploy/gpu-gateway.service`；Windows: [deploy/windows.md](deploy/windows.md)）。

## 设计要点

- **端口透明**：对外仍是服务惯例端口（Ollama 11434 / ComfyUI 8188 / Strata 8080），真实服务挪到内部端口并只绑 127.0.0.1，别人无感、也无法绕过网关。
- **互斥粒度**：优先卸载模型而不是停进程，切换 5–15s；"停进程"作为 Shell 模式的可选方案，需要配唤醒指令。
- **释放闭环**：释放指令执行完不算数，必须轮询 nvidia-smi 到阈值以下才放行；实测空闲基线 143/127 MiB，跑过模型后 cuda:0 会停在 271 MiB。
- **持有与忙碌分开**：加载着模型不等于正在生成；Ollama 的模型会一直占显存，卸载与否看的是「有没有在途请求」。
- **不打断任务**：ComfyUI 有任务在跑时默认等待其结束再释放，UI 可改为强制中断；实测运行中调 `/free` 返回 200 但不释放。
- **排队而非报错**：冲突请求挂起等待（默认 90s），超时才 503；排队过久触发饥饿保护，在下一个空闲间隙强制让出。

## 文档

- [前端说明与 API 契约](frontend/README.md)
- [后端指令清单](docs/backend-commands.md)
- [指令实测记录（健康检查 / 忙碌 / 释放 / 任务状态）](docs/command-probe.md)
- [Windows 部署指南](deploy/windows.md)
