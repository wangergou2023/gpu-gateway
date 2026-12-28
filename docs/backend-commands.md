# 后端指令清单

网关运行在 `wangergou` 用户下，Ollama 以 `ollama` 用户运行，ComfyUI 与 Strata 以 `wangergou` 运行。
本文是后端实现时要调用的全部外部指令，标注了实测结论。

## 0. 前置改造（尚未执行）

互斥要成立，两个后端必须只监听本机，否则局域网可以绕过网关直连：

| 服务 | 改哪里 | 改成 |
|---|---|---|
| Ollama | `ollama.service.d/override.conf` | `Environment="OLLAMA_HOST=127.0.0.1:21434"` |
| ComfyUI | `comfyui.service` 的 ExecStart | `run.sh --fg --host 127.0.0.1 --port 18188` |

网关对局域网暴露 11434 / 8188（透明接管），UI 在 127.0.0.1:9000。

## 1. 指令矩阵

| # | 用途 | 指令 | 何时 | 实测 / 注意 |
|---|---|---|---|---|
| 1 | Ollama 健康 | `GET /api/version` | 每 5s | 200，`{"version":"0.35.0"}`，0.3ms |
| 2 | ComfyUI 健康 | `GET /system_stats` | 每 5s | 200，含版本与设备显存 |
| 3 | Ollama 持有 | `GET /api/ps` → `/models` | 状态采样 | 非空=模型在显存；`keep_alive` 内空闲也非空 |
| 4 | Ollama 排空 | 对每个模型 `POST /api/generate {"model":x,"keep_alive":0}` | 释放时 | 5ms 返回；空闲时 0.7s 内归还；**生成中调用会排队**，流结束才生效，不中断生成；幂等 |
| 5 | ComfyUI 忙碌 | `GET /queue` → `queue_running` / `queue_pending` | 每 300ms | 全局可读，不需要 clientId |
| 6 | ComfyUI 终态 | `GET /history/{prompt_id}` | 提交后轮询 | 运行中无条目；完成后 `status_str` = success / error；中断是 `execution_interrupted` |
| 7 | ComfyUI 释放 | `POST /free {"unload_models":true,"free_memory":true}` | 队列空后 | 200 `{}`；**运行中调用无效** |
| 8 | ComfyUI 中断 | `POST /interrupt` | 强制释放 | 200；1s 内队列清空；任务进 history 标 error |
| 9 | ComfyUI 清队列 | `POST /queue {"clear":true}` | 强制释放 | 200；pending 清空，running 不受影响（实测 2 → 0） |
| 10 | 显存采样 | `nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv,noheader` | 每 300ms | 基线 143/127 MiB，跑过模型后 271/127 |
| 11 | 进程归因 | `nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory` + `/proc/<pid>/cmdline` | 渲染显存条 | `/proc/<pid>/cmdline` 可跨用户读；`ss -p` 看不到 ollama 的 pid |
| 12 | 自定义释放 | 配置里的 method / path / body | 释放时 | 待实现 |
| 13 | Shell 释放 | `sh -c "<command>"`，带超时与 cwd | 释放时 | 需要免密 sudo（systemctl） |
| 14 | 唤醒 | 执行启动命令 + 轮询 `readyPath` 到 200 | 目标离线时 | 未实测 |
| 15 | WebSocket 代理 | `GET /ws?clientId=...` Upgrade | 前端连入 | 101 正常；执行类事件只发给同 clientId 的连接 |
| 16 | Strata 健康 | `GET /health` | 每 5s | 200；无需鉴权；含 `model`、`loaded`、`api_key` 等 |
| 17 | Strata 状态 | `GET /v1/status`（Bearer API Key） | 状态采样 | 200；含 `engine`、`model`、`loaded`、`activity.in_flight`；旧版 404 时退回 `GET /status` 的 `busy`/`queued` |
| 18 | Strata 释放 | `POST /unload?wait=<秒>`，JSON 体 + Bearer API Key | 释放时 | 200 `{"status":"unloaded"\|"not loaded"}`；仍在生成返回 409；卸载模型但 HTTP 服务保持，下一次推理自动重载 |
| 19 | Strata 唤醒 | `strata runtime start --profile <name>` | 目标离线时 | 受管后台实例；`wake.readyPath` 用 `/health`，模型加载较慢建议 `timeoutSec` ≥ 300 |
| 20 | Strata 鉴权 | profile/run config 的 `api_key`，或 `strata launch --show-key` | 配置 | 填到服务配置 `strata.apiKey` 或环境变量 `STRATA_API_KEY`；客户端请求仍原样透传自己的 Header |

`/api/queue`、`/api/history` 等前缀别名同样可用（实测 200），后端统一用带 `/api` 的写法即可。

## 2. 状态判定

```
online(service)  = 健康检查连续失败 < 3 次
holding(ollama)  = /api/ps.models 非空
holding(comfyui) = 全局显存 used > 基线 + 阈值，且 ollama 不持有
working(ollama)  = 网关在途生成请求数 > 0
working(comfyui) = /queue 的 running + pending 非空，或刚提交的 prompt_id 还没进 history
working(strata)  = 网关在途生成请求数 > 0，或 /v1/status 的 activity.in_flight > 0（未配 API Key 时只看网关在途）
```

- **持有 ≠ 忙碌**：Ollama 的模型会一直占显存，空闲时 `/api/ps` 也非空；ComfyUI 跑完任务模型也还在。
- **忙碌才需要等**：`holding && !working` 直接卸；`holding && working` 才按策略等待或中断。
- **短任务漏判**：ComfyUI 小任务 350ms 就结束，`/queue` 采样可能看不到；提交时记下 `prompt_id`，轮询 `/history/{id}` 直到出现，才算真正结束。

持有归因：Ollama 用 `/api/ps` 直接判定；ComfyUI 与 Strata 通过进程归因分色。PID 归因用于 UI 的显存分色，属于增强，不是判定依据。

## 3. 切换流程

```
switch_to(target):
  if holder != null:
    if working(holder):
      if holder.release.onBusy == 'wait':
        wait until !working(holder), max holder.release.busyTimeoutSec
        if timeout: abort switch, 503 / 报错（不中断任务）
      else:
        if holder == comfyui: POST /interrupt; POST /queue {"clear": true}
        else: close in-flight streams   # 断开后生成 0.7s 内停止
    release(holder)              # 按配置：内置 / HTTP / Shell
    verify_vram()                # 所有参与互斥的卡 used <= freeBelowMiB，连续两次采样
  if !online(target): wake(target)
  grant(target)
```

释放失败策略取 `lease.onReleaseFailure`：`abort` 则中止并报错，`proceed` 才继续转发（不推荐）。

## 4. 给 UI 的数据

`GET /api/state` 需要汇总：

| 字段 | 来源 |
|---|---|
| `services[].online` / `latencyMs` | 健康检查 |
| `services[].vramMiB` | nvidia-smi 归因 |
| `services[].runningTasks` | Ollama 在途计数 / ComfyUI `queue_running` / Strata `activity.in_flight` 与网关在途的较大值 |
| `services[].pendingTasks` | ComfyUI `queue_pending`；Ollama / Strata 暂为 0 |
| `services[].queueDepth` | 网关自己的等待队列 |
| `lease.holder` / `sourceIp` / `expiresAt` | 网关状态机 |
| `gpus[]` | nvidia-smi + 归因 |
| `events[]` / `switchDurations[]` | 网关事件日志 |

## 5. 未验证 / 待定

1. 健康检查连续失败 → 离线 → 恢复的完整路径（需要停服务，没动）。
2. Ollama 流式 NDJSON 的代理（协议标准，但没实测过透传）。
3. Shell 释放 / 唤醒（需要免密 sudo，没改系统）。
4. 模型加载过程中 `/api/ps` 是否为空——影响网关重启时接管既有租约的竞态。
5. ComfyUI 的 `/ws` 代理是否需要重写 `clientId`（前端自己带，网关透传即可）。

场景验证脚本：[tools/scenario_test.py](../tools/scenario_test.py)，13 项全部通过。

完整的探测记录与耗时见 [command-probe.md](command-probe.md)。
