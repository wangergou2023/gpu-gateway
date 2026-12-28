# GPU Gateway 后端

aiohttp 单进程：管理 API + 静态 UI + 每个服务一个反向代理监听 + 租约状态机。

## 试跑（不动系统服务）

当前机器上 Ollama 在 `127.0.0.1:11434`、ComfyUI 在 `127.0.0.1:8188`、Strata 在 `127.0.0.1:18500`，直接用 dev 配置：

```bash
cd ~/gpu-gateway
GPU_GATEWAY_CONFIG=backend/config.dev.json \
  backend/.venv/bin/python backend/run.py
```

Windows（PowerShell）：

```powershell
cd ~\gpu-gateway
backend\.venv\Scripts\python.exe backend\run.py --config backend\config.dev.json
# 或直接用启停脚本
.\gateway.ps1 start
```

- 管理界面：<http://127.0.0.1:9000>
- 代理入口：`11435`（Ollama）、`8189`（ComfyUI）、`18501`（Strata）；配置里默认绑 `127.0.0.1`，要在局域网访问就在服务配置页把监听地址改成 `0.0.0.0`
- 真实服务完全不动，只是多了一层代理

## 生产拓扑

```
局域网 → 11434 / 8188 / 8080（网关）
             ↓
       127.0.0.1:21434（Ollama）
       127.0.0.1:18188（ComfyUI）
       127.0.0.1:18500（Strata）
```

需要两处系统改动（会写文件，需要 sudo）：

1. `/etc/systemd/system/ollama.service.d/override.conf`：
   `Environment="OLLAMA_HOST=127.0.0.1:21434"`
2. `/etc/systemd/system/comfyui.service` 的 ExecStart：
   `run.sh --fg --host 127.0.0.1 --port 18188`

Strata 本身可以只监听 `127.0.0.1`（桌面端/`strata runtime start` 的 profile 端口）；
默认配置按内部 `18500`、网关对外 `8080` 写好，按实际 profile 修改服务配置里的后端地址即可。
Strata 启用 API Key 时，把 key 填到服务配置页的「Strata API Key」（或环境变量
`STRATA_API_KEY`），网关用它调用 `/v1/status` 和 `/unload`；客户端请求仍原样透传
`Authorization` / `x-api-key`。

默认配置已经按这个拓扑写好（后端 21434/18188/18500，监听 11434/8188/8080），改完 systemd 后直接
`backend/run.py` 即可。**注意不要配置成 backend == listen，否则代理会指向自己。**

Windows 上的对应改法（`OLLAMA_HOST` 系统环境变量、ComfyUI 的 `--listen/--port`、任务计划程序开机自启）见 [../deploy/windows.md](../deploy/windows.md)。

## 结构

```
run.py              入口（--config / --log）
app/config.py       配置加载/校验/原子写（Linux ~/.config，Windows %APPDATA%）
app/events.py       事件日志（内存，200 条）
app/gpu.py          nvidia-smi 采样 + 进程归因（Linux 读 /proc，Windows 用 psutil）
app/clients.py      健康检查、/api/ps、/queue、Strata /v1/status + /unload、释放/中断/清队列、Shell
app/lease.py        租约状态机（单持有者、排队、空闲释放、强制切换）
app/runtime.py      状态聚合、释放执行、唤醒、给 UI 的快照
app/proxy.py        HTTP 流式 + WebSocket 反代 + 租约门控
app/server.py       管理 API、静态 UI、代理监听与热重绑
```

## 行为

- **轻请求直通**：`/api/tags`、`/system_stats`、静态资源、`/ws` 不抢租约，避免前端轮询触发切换。
- **重请求**：Ollama 的 `generate/chat/embed/v1/*`，ComfyUI 的 `POST /prompt`，Strata 的 `POST /v1/chat/completions`、`/v1/completions`、`/v1/messages`、`/v1/responses`、`/v1/images/generations`、`/completion`，需要先拿租约。
- **拿不到租约**：挂起等待 `maxWaitSec`，超时返回 `503` + `Retry-After`。
- **切换**：持有者空闲就直接释放；持有者忙碌时按 `release.onBusy` 等待或强制中断。
- **释放校验**：连续两次采样都低于 `freeBelowMiB` 才放行。
- **空闲释放**：没有在途请求、ComfyUI 队列为空、Strata 无在途请求，超过 `idleReleaseSec` 自动卸载并让出租约。
- **Strata 适配器**：健康检查 `GET /health`（无需鉴权，返回 model/loaded）；状态采样 `GET /v1/status`（需要 API Key，解析 `activity.in_flight`，旧版无该接口时退回 `GET /status`）；内置释放 `POST /unload?wait=<秒>`（JSON 请求体 + Bearer API Key，卸载模型但不停止服务，下一次推理会自动重新加载）。未配置 API Key 时状态采样失败只告警一次，忙碌判定回退到网关在途请求。
- **短任务保护**：ComfyUI `POST /prompt` 提交后 2 秒内强制视为忙，避免 300ms 级任务漏判。
- **Host 透传**：反代会保留原始 `Host`（并补 `X-Forwarded-*`）。ComfyUI 在 Host 是回环地址时会做 Origin 校验，改写 Host 会导致浏览器加载静态资源 403。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 租约、队列、服务运行态、GPU、事件、`platform`（windows/linux） |
| GET/PUT | `/api/config` | 读取 / 保存并热重绑代理端口 |
| POST | `/api/services/{id}/test` | 连通性测试 |
| POST | `/api/services/{id}/start` | 执行启动命令并等待就绪 |
| POST | `/api/services/{id}/release` | 立即释放（`?force=1/0`） |
| POST | `/api/services/{id}/release/preview` | 返回释放步骤 |
| POST | `/api/lease/switch` | `{"target": "comfyui"}` |
| GET | `/api/logs` | 事件 |

## 启动服务

每个服务可以配置启动命令（服务配置页 → 启动配置）：

| 字段 | 说明 |
|---|---|
| `command` | 必须能自己后台运行并立刻返回：`systemctl start`、`nohup … &`、`run.sh`（不带 `--fg`） |
| `cwd` | 工作目录，ComfyUI 的 `run.sh` 必须填自己的目录 |
| `env` | 额外环境变量，`KEY=VALUE` |
| `readyPath` | 启动后轮询这个路径直到 200 |
| `timeoutSec` | 命令超时 + 就绪等待上限 |

示例：

```jsonc
// ComfyUI（不需要 sudo，run.sh 自己会后台启动）
"wake": {
  "command": "./run.sh --host 0.0.0.0",
  "cwd": "/home/yourname/ComfyUI",
  "readyPath": "/system_stats",
  "timeoutSec": 120
}

// Ollama（需要免密 sudo，或者自己写 nohup 启动）
"wake": {
  "command": "sudo -n systemctl start ollama",
  "cwd": "",
  "readyPath": "/api/version",
  "timeoutSec": 90
}

// Strata（Terminal / 桌面端的受管 profile，Windows 可用 strata.cmd 完整路径）
"wake": {
  "command": "strata runtime start --profile app-1",
  "cwd": "",
  "readyPath": "/health",
  "timeoutSec": 300
}
```

Windows 上命令由 `cmd.exe` 执行，要后台启动用 `Start-Process -WindowStyle Hidden`（`start /b` 会阻塞到子进程退出）：

```jsonc
"wake": {
  "command": "powershell -NoProfile -Command \"Start-Process python -ArgumentList 'main.py','--listen','127.0.0.1','--port','18188' -WorkingDirectory 'C:\\ComfyUI' -WindowStyle Hidden\"",
  "readyPath": "/system_stats",
  "timeoutSec": 120
}
```

- 服务在线时点启动会直接返回 `already`，不会重复执行命令。
- 健康检查失败、且有请求需要这个服务时，也会自动走一次启动。
- 同一服务的启动请求有锁，不会并发执行两条命令。

## 已验证

- 代理 Ollama/ComfyUI 健康检查与流式响应
- Strata 只读联调：`/health`、`/v1/status`（含 API Key 透传）、`/api/services/strata/test`、释放计划预览；`/unload` 客户端逻辑由单测覆盖
- ComfyUI WebSocket `/ws` 透传（同 clientId 能收到 execution 事件）
- 空闲持有直接卸载（0.8s，释放 19.8GB）
- 忙碌时排队 3s 后 503
- 轻请求不触发切换
- 修改监听端口热重绑
- 前端通过真实 API 完成释放、切换

场景脚本见 [../tools/scenario_test.py](../tools/scenario_test.py)。

## 限制 / TODO

- `ui.authToken` 还没校验；UI 默认只绑 127.0.0.1。
- 启动/唤醒已用临时 dummy 服务验证过；真实 ComfyUI/Ollama 的启动命令还没实际停服务测试。
- 自定义 HTTP/Shell 释放已实现但未实测。
- `lease.policy`（FIFO/优先级）、`starvationSec`、`release.retries` 还没生效。
- 管理员在服务忙碌且策略为“等待”时点立即释放，会占住租约锁直到超时（最长 600s）。
- 修改 UI 监听地址/端口需要重启进程。
- 配置校验只覆盖结构，不校验端口占用（启动时 bind 失败会记日志）。
- ComfyUI 快任务靠 2 秒宽限，没有做 `prompt_id` + `/history` 的精确跟踪。
