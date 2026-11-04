#!/usr/bin/env bash
# GPU Gateway 启停脚本
#
#   ./gateway.sh start              # 试跑模式（dev 配置，代理 11435/8189）
#   ./gateway.sh start --prod       # 生产配置（~/.config/gpu-gateway/config.json）
#   ./gateway.sh start --foreground # 前台运行，Ctrl+C 停止
#   ./gateway.sh stop | restart | status | logs | build
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$ROOT/backend/.venv/bin/python"
PID_FILE="$ROOT/backend/.gateway.pid"
LOG_FILE="$ROOT/backend/.gateway.log"
DEV_CONFIG="$ROOT/backend/config.dev.json"
PROD_CONFIG="${HOME}/.config/gpu-gateway/config.json"

CONFIG="${GPU_GATEWAY_CONFIG:-$DEV_CONFIG}"
FOREGROUND=0
BUILD=0

usage() {
  cat <<EOF
用法: ./gateway.sh <命令> [选项]

命令:
  start        启动（默认后台）
  stop         停止
  restart      重启
  status       查看状态
  logs         跟踪日志
  build        按 http 模式重新构建前端

选项:
  --prod                 使用生产配置 $PROD_CONFIG
  --config <path>        指定配置文件
  --foreground, --fg     前台运行
  --build                启动前先构建前端

示例:
  ./gateway.sh start
  ./gateway.sh start --prod
  ./gateway.sh logs
EOF
}

CMD="${1:-start}"
if [[ $# -gt 0 ]]; then shift; fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prod) CONFIG="$PROD_CONFIG" ;;
    --config) CONFIG="${2:?--config 需要路径}"; shift ;;
    --config=*) CONFIG="${1#*=}" ;;
    --foreground|--fg) FOREGROUND=1 ;;
    --build) BUILD=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage; exit 1 ;;
  esac
  shift
done

ensure_python() {
  if [[ ! -x "$PY" ]]; then
    echo "› 创建 venv 并安装依赖…"
    python3 -m venv "$ROOT/backend/.venv"
    "$ROOT/backend/.venv/bin/pip" install -q --upgrade pip
    "$ROOT/backend/.venv/bin/pip" install -q -r "$ROOT/backend/requirements.txt"
  fi
}

ensure_config() {
  if [[ -f "$CONFIG" ]]; then
    return 0
  fi
  if [[ "$CONFIG" == "$DEV_CONFIG" ]]; then
    echo "› 生成 dev 配置: $CONFIG"
    cd "$ROOT"
    "$PY" - "$CONFIG" <<'PY'
import json
import sys
sys.path.insert(0, "backend")
from app.config import DEFAULT_CONFIG

cfg = json.loads(json.dumps(DEFAULT_CONFIG))
cfg["ui"] = {"host": "127.0.0.1", "port": 9000, "authToken": ""}
for service in cfg["services"]:
    service["listen"] = {
        "host": "127.0.0.1",
        "port": 11435 if service["id"] == "ollama" else 8189,
    }
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    handle.write(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
PY
  else
    echo "› 配置不存在，首次启动会按默认值生成: $CONFIG"
  fi
}

ui_url() {
  "$PY" - "$CONFIG" <<'PY' 2>/dev/null || echo "http://127.0.0.1:9000"
import json
import sys
try:
    cfg = json.load(open(sys.argv[1]))
    ui = cfg["ui"]
    host = "127.0.0.1" if ui.get("host") in ("0.0.0.0", "") else ui.get("host", "127.0.0.1")
    print(f"http://{host}:{ui.get('port', 9000)}")
except Exception:
    print("http://127.0.0.1:9000")
PY
}

print_summary() {
  "$PY" - "$CONFIG" <<'PY' 2>/dev/null || true
import json
import sys
cfg = json.load(open(sys.argv[1]))
ui = cfg["ui"]
host = "127.0.0.1" if ui["host"] in ("0.0.0.0", "") else ui["host"]
print(f"  管理界面  http://{host}:{ui['port']}")
for service in cfg["services"]:
    print(f"  {service['name']:<7}  {service['listen']['host']}:{service['listen']['port']}  →  {service['backend']}")
PY
}

find_pid() {
  local pid=""
  if [[ -f "$PID_FILE" ]]; then
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      printf '%s' "$pid"
      return 0
    fi
    rm -f "$PID_FILE"
  fi
  pid="$(pgrep -f 'backend/run.py' 2>/dev/null | head -1 || true)"
  if [[ -n "$pid" ]]; then
    printf '%s' "$pid"
  fi
}

do_build() {
  if [[ ! -d "$ROOT/frontend/node_modules" ]]; then
    echo "✗ frontend/node_modules 不存在，先执行: cd frontend && npm install" >&2
    return 1
  fi
  echo "› 构建前端（VITE_API_MODE=http）…"
  (cd "$ROOT/frontend" && VITE_API_MODE=http npm run build)
}

do_start() {
  ensure_python
  ensure_config

  local pid
  pid="$(find_pid || true)"
  if [[ -n "$pid" ]]; then
    echo "✓ 已在运行 (pid $pid)"
    print_summary
    return 0
  fi

  if [[ "$BUILD" -eq 1 ]]; then
    do_build
  fi

  local url
  url="$(ui_url)"
  echo "› 启动网关…"
  {
    echo "===== $(date '+%F %T') start ($CONFIG) ====="
  } >>"$LOG_FILE"

  if [[ "$FOREGROUND" -eq 1 ]]; then
    exec env GPU_GATEWAY_CONFIG="$CONFIG" "$PY" "$ROOT/backend/run.py"
  fi

  nohup env GPU_GATEWAY_CONFIG="$CONFIG" "$PY" "$ROOT/backend/run.py" >>"$LOG_FILE" 2>&1 &
  pid=$!
  echo "$pid" >"$PID_FILE"

  local ok=0
  for _ in $(seq 1 40); do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "✗ 启动失败，最近日志：" >&2
      tail -n 20 "$LOG_FILE" >&2
      rm -f "$PID_FILE"
      return 1
    fi
    if curl -fsS -m 1 "$url/api/state" >/dev/null 2>&1; then
      ok=1
      break
    fi
    sleep 0.25
  done

  if [[ "$ok" -ne 1 ]]; then
    echo "✗ 进程在跑但 $url 未就绪，查看日志：./gateway.sh logs" >&2
    return 1
  fi

  echo "✓ 已启动 (pid $pid)"
  print_summary
  echo "  日志      $LOG_FILE"
}

do_stop() {
  local pid
  pid="$(find_pid || true)"
  if [[ -z "$pid" ]]; then
    echo "• 未运行"
    rm -f "$PID_FILE"
    return 0
  fi
  echo "› 停止 (pid $pid)…"
  kill "$pid" 2>/dev/null || true
  for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "! 未响应，强制结束"
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  echo "✓ 已停止"
}

do_status() {
  local pid
  pid="$(find_pid || true)"
  if [[ -z "$pid" ]]; then
    echo "• 未运行"
    print_summary || true
    return 1
  fi
  echo "✓ 运行中  pid=$pid  已运行 $(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ' || echo '?')"
  print_summary
  local url
  url="$(ui_url)"
  if curl -fsS -m 2 "$url/api/state" >/dev/null 2>&1; then
    echo "  健康检查  正常"
    local tmp
    tmp="$(mktemp)"
    curl -s "$url/api/state" >"$tmp"
    "$PY" - "$tmp" <<'PY' 2>/dev/null || true
import json
import sys
state = json.load(open(sys.argv[1]))
print("  当前持有  " + (state["lease"]["holder"] or "空闲"))
for svc in state["services"]:
    online = "在线" if svc["online"] else "离线"
    print("  %-7s  %s  %s  显存 %d MiB" % (svc["id"], online, svc["state"], svc["vramMiB"]))
PY
    rm -f "$tmp"
  else
    echo "  ✗ 健康检查失败"
    return 1
  fi
}

case "$CMD" in
  start) do_start ;;
  stop) do_stop ;;
  restart) do_stop; do_start ;;
  status) do_status ;;
  logs) touch "$LOG_FILE"; tail -n 50 -f "$LOG_FILE" ;;
  build) do_build ;;
  -h|--help|help) usage ;;
  *) echo "未知命令: $CMD" >&2; usage; exit 1 ;;
esac
