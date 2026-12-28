# GPU Gateway · 前端

Ollama / ComfyUI / Strata 互斥网关的管理界面。Vue 3 + TypeScript + Vite，无 UI 框架依赖，样式为手写设计系统。

当前默认使用**内置 mock 数据**，可以完整走通所有交互；后端就绪后切换一个环境变量即可对接。

## 运行

```bash
cd frontend
npm install
npm run dev          # http://127.0.0.1:5173（mock 数据）
```

对接真实后端（后端监听 `127.0.0.1:9000`，Vite 已配好 `/api` 代理）：

```bash
VITE_API_MODE=http npm run dev
```

生产构建：

```bash
npm run build        # 输出 dist/，交给网关进程静态托管
npm run preview      # 本地预览构建产物
npm run typecheck    # vue-tsc 类型检查
```

## 页面

| 路由 | 页面 | 内容 |
|---|---|---|
| `#/` | 总览 | 当前租约（持有者、来源 IP、倒计时）、等待队列、各服务的转发/后端地址与显存、GPU 堆叠占用条、最近切换 |
| `#/services` | 服务配置 | 基本信息、访问地址（后端 + 转发监听，Strata 含 API Key）、健康检查、占用判定、释放显存（内置 / HTTP / Shell）、唤醒指令、租约覆盖 |
| `#/settings` | 全局设置 | 参与互斥的显卡、释放阈值与采样、租约调度、管理界面监听与 Token、配置导入导出 |
| `#/logs` | 事件日志 | 最近切换耗时、级别/服务/关键字过滤 |

## 目录

```
src/
  api/
    index.ts        # mock / http 适配器选择（VITE_API_MODE）
    mock.ts         # 内存态模拟：租约、队列、显存、日志、切换动作
    http.ts         # 真实后端契约（fetch）
  components/       # 侧栏、顶栏、Icon、Modal、Toast、SaveBar
  composables/      # useModal / useToast
  stores/gateway.ts # 配置 + 运行时状态，1s 轮询
  utils/            # 格式化、释放计划生成、表单校验、深拷贝
  views/            # 四个页面
  types.ts          # 配置 / 状态 / API 数据结构
```

## 已实现的交互

- 编辑即进入未保存状态，底部弹出保存条；有校验错误时禁止保存并标红字段
- 端口冲突、URL 格式、JSON 合法性、Shell 命令非空等前端校验
- 释放指令三选一，随配置实时生成「执行计划」；试运行只预览、不发请求
- 任务占用时可配置「等待任务结束 / 直接释放」，默认等待，等待超时放弃切换而不是杀任务
- 服务离线时卡片上出现「启动」按钮；启动命令、工作目录、环境变量、就绪探测都可配置
- 立即释放 / 强制切换 / 试运行均有二次确认弹窗，并展示影响面
- 切换服务 tab 不会丢失未保存的草稿
- 配置导入 / 导出
- mock 模式下状态会随时间推进：倒计时归零 → 自动释放 → 队列补位

## 后端契约

所有接口返回 JSON，错误用非 2xx + `{ "error": "..." }`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 租约、队列、服务运行态、GPU、事件、切换耗时 |
| GET | `/api/config` | 完整配置 |
| PUT | `/api/config` | 保存并应用（端口变更需重绑监听） |
| POST | `/api/services/{id}/test` | 连通性测试 |
| POST | `/api/services/{id}/release` | 立即释放显存 |
| POST | `/api/services/{id}/release/preview` | 返回释放步骤（不执行） |
| POST | `/api/lease/switch` | `{ "target": "comfyui" }` 强制切换 |
| GET | `/api/logs` | 事件日志 |

数据结构见 `src/types.ts`。

> 注意：UI 能执行 Shell 释放指令，暴露到局域网时必须设置访问 Token。
