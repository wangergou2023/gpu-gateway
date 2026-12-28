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
USER_UNIT="gpu-gateway"
LOG_FILE="$ROOT/backend/.gateway.log"
DEV_CONFIG="$ROOT/backend/config.dev.json"
PROD_CONFIG="${HOME}/.config/gpu-gateway/config.json"

CONFIG="${GPU_GATEWAY_CONFIG:-$DEV_CONFIG}"
FOREGROUND=0
BUILD=0
NOBUILD=0

usage() {
  cat <<EOF
用法: ./gateway.sh <命令> [选项]

命令:
  start        启动（前端产物缺失或过期会自动构建）
  stop         停止
  restart      重启
  status       查看状态
  logs         跟踪日志
  build        重新构建前端（首次会自动装依赖）

选项:
  --prod                 使用生产配置 $PROD_CONFIG
  --config <path>        指定配置文件
  --foreground, --fg     前台运行
  --build                强制重建前端
  --no-build             跳过前端构建（纯 API 或排障时用）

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
    --no-build) NOBUILD=1 ;;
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
cfg["ui"] = {"host": "0.0.0.0", "port": 9000, "authToken": ""}
endpoints = {
    "ollama": ("http://127.0.0.1:11434", 11435),
    "comfyui": ("http://127.0.0.1:8188", 8189),
    "strata": ("http://127.0.0.1:18500", 18501),
}
for service in cfg["services"]:
    backend, port = endpoints.get(
        service["id"], (service["backend"], service["listen"]["port"])
    )
    service["listen"] = {
        "host": "127.0.0.1",
        "port": port,
    }
    service["backend"] = backend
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
import subprocess
import sys

cfg = json.load(open(sys.argv[1]))
ui = cfg["ui"]
bind = ui["host"] or "127.0.0.1"


def lan_ips() -> list:
    """所有非回环 IPv4。机器有多块网卡时，别猜用户从哪个网段访问。"""
    try:
        out = subprocess.run(
            ["hostname", "-I"], capture_output=True, text=True, timeout=3
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [ip for ip in out.split() if ip and not ip.startswith("127.") and ":" not in ip]


if bind in ("0.0.0.0", "::"):
    print(f"  管理界面  http://127.0.0.1:{ui['port']}")
    ips = lan_ips()
    if ips:
        urls = "  ".join(f"http://{ip}:{ui['port']}" for ip in ips)
        print(f"            {urls}  (监听 {bind}，局域网可访问)")
    else:
        print(f"            监听 {bind}，但取不到局域网地址")
else:
    print(f"  管理界面  http://{bind}:{ui['port']}")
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

have_cmd() { command -v "$1" >/dev/null 2>&1; }

# 非交互 shell（ssh / systemd）通常没有 nvm 的 PATH，兜底找一下
ensure_npm_on_path() {
  if have_cmd npm; then
    return 0
  fi
  local candidate
  for candidate in "$HOME"/.nvm/versions/node/*/bin; do
    if [[ -x "$candidate/npm" ]]; then
      export PATH="$candidate:$PATH"
      return 0
    fi
  done
  return 1
}

# 首次运行自动装依赖；有 lock 就用 npm ci（不改 package-lock.json）
ensure_frontend_deps() {
  if [[ -d "$ROOT/frontend/node_modules" ]]; then
    return 0
  fi
  if ! ensure_npm_on_path; then
    echo "✗ 没有 npm（也没在 nvm 里找到 node），无法构建前端；装 Node.js 后重试，或用 --no-build 跳过" >&2
    return 1
  fi
  echo "› 安装前端依赖（首次需要联网）…"
  if [[ -f "$ROOT/frontend/package-lock.json" ]]; then
    if (cd "$ROOT/frontend" && npm ci --no-audit --no-fund); then
      return 0
    fi
    echo "! npm ci 失败，改用 npm install"
  fi
  (cd "$ROOT/frontend" && npm install --no-audit --no-fund)
}

# 产物是否存在，且不比源码旧
frontend_is_fresh() {
  local index="$ROOT/frontend/dist/index.html"
  [[ -f "$index" ]] || return 1
  local newer
  newer="$(find "$ROOT/frontend/src" "$ROOT/frontend/index.html" \
                 "$ROOT/frontend/package.json" "$ROOT/frontend/vite.config.ts" \
                 -newer "$index" -print -quit 2>/dev/null || true)"
  [[ -z "$newer" ]]
}

systemd_managed() {
  # 装了用户级 systemd 单元就让 systemd 管，别再起第二个进程抢端口
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl --user list-unit-files "${USER_UNIT}.service" --no-legend --no-pager 2>/dev/null \
    | grep -q "${USER_UNIT}.service"
}

systemd_active() {
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl --user is-active --quiet "${USER_UNIT}.service" 2>/dev/null
}

delegate() {
  local action="$1"
  echo "› 由 systemd 托管（用户级 ${USER_UNIT}.service），转交 systemctl --user ${action}"
  systemctl --user "$action" "$USER_UNIT" || return 1
  if [[ "$action" != "stop" ]]; then
    sleep 1
    print_summary
  fi
}

do_build() {
  ensure_frontend_deps || return 1
  ensure_npm_on_path || return 1
  echo "› 构建前端（VITE_API_MODE=http）…"
  if ! (cd "$ROOT/frontend" && VITE_API_MODE=http npm run build); then
    echo "✗ 前端构建失败" >&2
    return 1
  fi
}

do_start() {
  ensure_python
  ensure_config

  # 前端产物缺失或过期就自动构建，省得「起了后端但页面 503」
  local built=0
  if [[ "$NOBUILD" -eq 1 ]]; then
    if ! frontend_is_fresh; then
      echo "! 跳过前端构建（--no-build），页面可能不可用" >&2
    fi
  elif [[ "$BUILD" -eq 1 ]] || ! frontend_is_fresh; then
    if ! do_build; then
      echo "✗ 前端构建失败，中止启动；可加 --no-build 跳过" >&2
      return 1
    fi
    built=1
  fi

  local pid
  pid="$(find_pid || true)"
  if [[ -n "$pid" ]]; then
    echo "✓ 已在运行 (pid $pid)"
    if [[ "$built" -eq 1 ]]; then
      echo "  前端已重新构建，刷新页面即可生效（后端无需重启）"
    fi
    print_summary
    return 0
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
  start)
    if systemd_managed; then
      if [[ "$BUILD" -eq 1 ]] || ! frontend_is_fresh; then
        do_build || exit 1
      fi
      delegate restart
      exit $?
    fi
    do_start
    ;;
  stop)
    # 只认"正在由 systemd 跑"；刚装好单元但还残留手动进程时，仍然走 do_stop
    if systemd_active; then
      delegate stop
      exit $?
    fi
    do_stop
    ;;
  restart)
    if systemd_managed; then
      delegate restart
      exit $?
    fi
    do_stop; do_start
    ;;
  status) do_status ;;
  logs) touch "$LOG_FILE"; tail -n 50 -f "$LOG_FILE" ;;
  build) do_build ;;
  -h|--help|help) usage ;;
  *) echo "未知命令: $CMD" >&2; usage; exit 1 ;;
esac
