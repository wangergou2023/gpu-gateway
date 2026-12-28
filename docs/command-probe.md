# 后端依赖指令实测

实测环境：RTX 4060 Ti 16G（cuda:0）+ RTX 3060 12G（cuda:1），Ollama 0.35.0、ComfyUI 0.37.0（torch 2.14.0+cu130）。
测试时间 2026-10-31 20:44–20:48。测试后两个服务均已恢复空闲。

## 1. 健康检查

| 服务 | 指令 | 结果 |
|---|---|---|
| Ollama | `GET /api/version` | `200` · `{"version":"0.35.0"}` · 0.3 ms |
| Ollama | `GET /` | `200` · 纯文本 `Ollama is running` |
| ComfyUI | `GET /system_stats` | `200` · 含 `comfyui_version`、两台设备的 `vram_total/free` · 2.1 ms |
| 服务不可达 | `GET http://127.0.0.1:21434/api/version` | curl exit 7（连接拒绝），无 HTTP 状态码 |

两个健康检查都返回 `application/json; charset=utf-8`，可以直接解析。

## 2. 忙碌 / 持有判定

| 服务 | 信号 | 空闲 | 忙碌 |
|---|---|---|---|
| Ollama | `GET /api/ps` → `/models`（持有） | `{"models":[]}` | 数组含 `name`、`size_vram`、`expires_at`、`context_length` |
| ComfyUI | `GET /queue`（忙碌） | `queue_running: []`、`queue_pending: []` | 提交 8 个任务后立即查询：`running: 1`、`pending: 7` |

注意这两个信号含义不同：

- **持有**：模型在显存里。Ollama 有 `keep_alive`，请求结束 5 分钟内仍持有；ComfyUI 生成完也会把模型留在显存。
- **忙碌**：正在执行。Ollama 没有暴露"当前请求数"的接口，只能由网关自己统计在途生成请求；ComfyUI 用 `/queue` 判断。

持有但空闲时可以直接卸载，不需要等待；忙碌时才需要按策略等待或中断。

Ollama 加载后的真实返回（节选）：

```json
{"models":[{"name":"qwen3.8-27b:latest","size":18646680203,
  "size_vram":18646680203,"context_length":32768,
  "details":{"parameter_size":"27.3B","quantization_level":"Q4_K_M"},
  "expires_at":"2026-10-31T20:46:20.508766468+08:00"}]}
```

## 3. 释放显存

### Ollama

```bash
POST /api/generate
{"model":"qwen3.8-27b:latest","keep_alive":0}
```

| 指标 | 实测 |
|---|---|
| 接口耗时 | 5 ms，`200` |
| 返回 | `{"done":true,"done_reason":"unload","response":""}` |
| 显存归还 | 调用后 ~350 ms 内完成（18.6 GB → 基线） |
| `/api/ps` | 调用后立即为空 |
| 对未加载模型再调一次 | `200`，**不会触发加载**，显存不变（幂等，可安全全量调用） |

27B 冷加载 + 生成 1 token：**18.74 s**（其中 `load_duration` 18.36 s），显存占用 cuda:0 11.4 GB、cuda:1 8.6 GB。

### ComfyUI

```bash
POST /free
{"unload_models":true,"free_memory":true}
```

| 场景 | 结果 |
|---|---|
| 空闲时调用 | `200 {}` |
| **任务运行中调用** | `200`，但显存**不释放**（3.3 GB 一直占着） |
| 任务结束后 | 显存回到 271 MiB，模型已卸载 |

## 3.5 ComfyUI 任务状态（三层）

| 层 | 接口 | 能拿到什么 | 限制 |
|---|---|---|---|
| 队列 | `GET /queue`（或 `/api/queue`） | `queue_running` / `queue_pending`，条目含 `prompt_id`、`client_id` | 只有"在不在队列"，没有进度 |
| 单任务 | `GET /history/{prompt_id}` | `status.status_str`（success / error）、`completed`、`messages`、`outputs` | 完成或失败后才写入；运行中查不到 |
| 实时 | `ws://host/ws?clientId=...` | `status`（queue_remaining）、`execution_start`、`executing`、`progress_state`、`executed`、`execution_success`、`execution_error` | 执行类事件只发给 clientId 匹配的 socket，不广播 |

实测：

- 运行中：`/queue` 的 `queue_running` 有 1 条；`/history/{id}` 没有条目。
- 中断：`POST /interrupt` → 200，1 秒内队列清空；任务进入 history，`status_str: error`、`completed: false`，消息为 `execution_interrupted`。
- 失败：history 里 `status_str: error`，消息 `execution_error` 带 `node_id`、`node_type`、`exception_message`。
- 快任务：350 ms 就跑完的预览任务，`/queue` 采样可能看不到，但 `/history/{id}` 一定能查到。
- 广播范围：用 observer 这个 clientId 连接、另一个 client 提交任务，observer 只收到 `status`，收不到 `execution_*` / `progress_state`。

对网关的含义：

- **忙碌判定**用全局的 `/queue`，不需要 clientId。
- **短任务漏判**靠 `POST /prompt` 返回的 `prompt_id` + 轮询 `/history/{id}` 解决，比只看 `/queue` 可靠。
- **强制释放**先 `/interrupt`，再确认队列空，再 `/free`；被中断的任务可从 `execution_interrupted` 区分。
- **进度展示**不要把网关自己连的 ws 当数据源，透传浏览器自己的 ws 即可。

## 3.5 生成中的行为（场景测试补充）

| 操作 | 实测结果 |
|---|---|
| 生成中 `keep_alive:0` | 200 立即返回、`done_reason=unload`，**但生成继续**；流结束后模型才卸载，0.7s 内显存归还 |
| 生成中断开客户端 | GPU 利用率 0.7s 内从 40–58% 降到 0%，生成中止；但模型仍在显存（`keep_alive`），必须再调卸载 |
| 释放校验 | 两次 300ms 采样都低于阈值才算完成；整体 0.7s 左右 |
| 加载过程中显存 | 会从 2.1G 持续涨到 3.3G，释放校验必须等采样稳定，不能只看单次 |

结论：**等待策略**可以直接「先发卸载、让它排队」，流结束自动生效，不需要自己轮询在途请求；**强制策略**必须「先断开客户端连接」再发卸载，单发 `keep_alive:0` 停不下生成。

## 4. 代理相关

| 项 | 结果 |
|---|---|
| ComfyUI `/ws` 握手 | `101 Switching Protocols`，`Sec-WebSocket-Accept` 正常 |
| ComfyUI `/queue` 快任务 | 8 个小任务总计约 350 ms 跑完，短于 300 ms 轮询间隔 |

## 5. 结论与后端注意事项

1. **释放不能看 200。** 两个接口都是"已受理"，不是"已归还"。必须轮询 `nvidia-smi` 到阈值以下，最好连续两次采样都低于阈值再放行。
2. **ComfyUI 运行中调 `/free` 无效。** 必须先确认 `/queue` 两个数组都为空，再调释放，再校验显存。因此默认策略是等待任务结束（UI 可配置为强制中断）。
3. **阈值不能用 0。** 空闲基线本身就有 143/127 MiB（ComfyUI 常驻上下文）；经历一次模型加载/卸载后 cuda:0 会停在 271 MiB（CUDA 缓存分配器保留 ~128 MB）。建议 1024 MiB，与 UI 默认值一致。
4. **快任务会逃过轮询。** ComfyUI 小任务 350 ms 就结束，300 ms 的 `/queue` 采样可能完全看不到。网关需要自己记录 `POST /prompt` 的在途状态（提交后一小段时间内直接视为忙），不能只靠队列。
5. **Ollama 卸载是幂等的**，可以放心对 `/api/ps` 全量调用；接口 5 ms 返回，不会阻塞。
6. **冷启动预算**：27B 首次请求 18.7 s，切换总预算要 ≥ 25 s（释放 1 s + 加载 18 s + 余量），UI 的 90 s 最大等待够用。
7. **WebSocket 必须真代理**，不能只做普通 HTTP 反代。
8. **ComfyUI 一次异常任务能占住 GPU 97 s**（实测），所以"运行中不抢占"和后台强制打断按钮都是必要的。

## 6. 尚未验证

- 服务离线时健康检查的失败判定（需要停服务，没动）。
- Ollama 流式响应（NDJSON）的代理行为（标准协议，风险低）。
- 模型**加载过程中** `/api/ps` 是否为空——影响"网关重启时接管既有租约"的竞态，接入时建议同时参考 `nvidia-smi` 占用，而不只看 `/api/ps`。

## 7. Strata（2026-12-28 只读实测）

本机 Strata Desktop 运行的 profile 为 `app-1`，引擎 `0.1.94`，后端
`http://127.0.0.1:18500`，API Key 写在 profile 的 source config（`.strata/data/native-instances/*.json`）
的 `api_key` 字段里。

| 指令 | 结果 |
|---|---|
| `GET /health`（无需鉴权） | 200：`{"status":"ok","model":"qwen4-...","loaded":true,"api_key":true,"service":"strata",...}` |
| `GET /v1/status`（无 Key） | 401 `missing or wrong API key` |
| `GET /v1/status`（Bearer Key） | 200：含 `engine:"0.1.94"`、`model`、`loaded:true`、`auto_load:true`、`activity.in_flight:0` |
| `GET /status`（Bearer Key） | 200：`{"busy":false,"queued":0,...}`；旧版无 `/v1/status` 时可作降级来源 |
| `POST /unload`（非 JSON） | 415 `send application/json`，无副作用 |
| `POST /unload`（无 Key） | 401，无副作用 |
| `POST /unload?wait=N`（JSON + Key） | 等待在途请求结束（最多 N 秒，上限 3600）；200 `unloaded` / `not loaded`，仍忙返回 409 |

注意：

- Strata 的 `/unload` 只卸载引擎/模型并归还显存，HTTP 服务仍在；下一次推理请求会自动重新加载
  （`auto_load:true`）。因此释放后服务仍在 `online`，无需重新执行唤醒命令。
- 客户端推理请求必须带 Strata 自己的 API Key；网关代理原样透传 `Authorization` / `x-api-key`，
  网关自己的管理 API Key 只用于状态采样和 `/unload`。
- 本次只做了只读探测，没有对运行中的模型执行真实卸载（避免影响当前占用的 19GB 显存）；
  `/unload` 客户端与运行时释放流程由 `backend/tests/test_strata_adapter.py` 覆盖。
