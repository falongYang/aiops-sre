#!/usr/bin/env bash
# =============================================================================
# 智能运维监控平台 —— 一键启动脚本
# -----------------------------------------------------------------------------
# 作用：自动定位应用目录（含 server.py），加载 .env，后台启动服务，
#       并等待健康检查通过后打印访问地址。适用于：
#         · 已安装部署（/opt/ops-platform，含 systemd 单元时自动委派）
#         · 开发/交付目录（ops-deploy/app、code、ops_publish 等）
#
# 用法：
#   ./start.sh                      # 自动探测当前/相邻目录的应用
#   ./start.sh --dir /opt/ops-platform
#   ./start.sh --port 9090          # 临时覆盖端口（不改动 .env）
#   ./start.sh --stop               # 停止已运行的服务
#   ./start.sh --status             # 仅查看运行状态
#   INSTALL_DIR=/opt/ops-platform ./start.sh
#
# 说明：
#   · 后台进程 PID 写入 <运行基目录>/.ops.pid，端口写入 .ops.port
#   · 运行基目录：安装态为 INSTALL_DIR（<X>/app 的父目录）；否则为应用目录自身
#   · 健康检查绕过出网 http(s)_proxy，避免误伤本地探测
#   · 停止/重启/日志/备份等完整运维请用 install.sh
# =============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ---- 颜色 ----
if [ -t 1 ]; then
  C_OK=$'\033[32m'; C_WARN=$'\033[33m'; C_ERR=$'\033[31m'; C_RST=$'\033[0m'
else
  C_OK=""; C_WARN=""; C_ERR=""; C_RST=""
fi
log()  { printf '%s[ops-start]%s %s\n' "$C_OK" "$C_RST" "$*"; }
warn() { printf '%s[ops-start]%s %s\n' "$C_WARN" "$C_RST" "$*" >&2; }
err()  { printf '%s[ops-start]%s %s\n' "$C_ERR" "$C_RST" "$*" >&2; }
die()  { err "$*"; exit 1; }

# ---- 参数 ----
APP_DIR=""; PORT_OVERRIDE=""; ACTION="start"
while [ $# -gt 0 ]; do
  case "$1" in
    --dir)    APP_DIR="$2"; shift 2;;
    --port)   PORT_OVERRIDE="$2"; shift 2;;
    --stop)   ACTION="stop"; shift;;
    --status) ACTION="status"; shift;;
    -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0;;
    *) shift;;
  esac
done

# ---- 探测应用根（含 server.py 的目录）----
detect_app() {
  local c=()
  # 优先级：显式指定 > 脚本所在目录 > 当前目录 > 常见相邻目录 > 安装目录
  [ -n "$APP_DIR" ] && c+=("$APP_DIR" "$APP_DIR/app")
  c+=("$HERE" "$(pwd)")
  [ -d "$HERE/app" ]           && c+=("$HERE/app")
  [ -d "$HERE/../code" ]       && c+=("$HERE/../code")
  [ -d "$HERE/../ops_publish" ] && c+=("$HERE/../ops_publish")
  [ -n "${INSTALL_DIR:-}" ]    && c+=("$INSTALL_DIR" "$INSTALL_DIR/app")
  for d in "${c[@]}"; do
    [ -f "$d/server.py" ] && { echo "$d"; return 0; }
  done
  return 1
}

APP_ROOT="$(detect_app)" || die "找不到 server.py，请用 --dir 指定安装/源码目录"
log "应用目录: $APP_ROOT"

# ---- 运行基目录（运行时文件 .env/.ops.pid/.ops.port/logs 的位置）----
RT_BASE="$APP_ROOT"
if [ "$(basename "$APP_ROOT")" = "app" ]; then
  parent="$(dirname "$APP_ROOT")"
  if [ -f "$parent/.env" ] || [ -f "$parent/.ops.pid" ] || [ -f "$parent/.ops.port" ]; then
    RT_BASE="$parent"
  fi
fi
RT_LOG="$RT_BASE/logs"; RT_ENV="$RT_BASE/.env"
PIDFILE="$RT_BASE/.ops.pid"; PORTFILE="$RT_BASE/.ops.port"

# ---- 加载 .env ----
load_env() {
  [ -f "$RT_ENV" ] || return 0
  while IFS='=' read -r k v; do
    case "$k" in ''|\#*) continue;; esac
    v="${v%\"}"; v="${v#\"}"; v="${v% #*}"; v="$(echo "$v" | sed 's/ *$//')"
    export "$k=$v"
  done < "$RT_ENV"
}
load_env
PORT="${PORT_OVERRIDE:-${PORT:-8080}}"
export PORT

# ---- 基础工具 ----
need() { command -v "$1" >/dev/null 2>&1 || die "缺少必要命令: $1"; }
is_running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; }

read_port_file() { [ -f "$PORTFILE" ] && cat "$PORTFILE" 2>/dev/null || echo "$PORT"; }

systemd_active() {
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl cat ops-platform.service >/dev/null 2>&1 || return 1
  return 0
}

# ---- 健康检查（绕过出网代理）----
wait_health() {
  local port="$1" tries="${2:-60}" i
  for ((i=1; i<=tries; i++)); do
    if env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
         curl -sf "http://localhost:${port}/api/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.4
  done
  return 1
}

# ---- 动作：状态 ----
do_status() {
  if systemd_active; then
    if systemctl is-active --quiet ops-platform; then
      log "systemd 运行中: ops-platform (端口 $(read_port_file))"
    else
      log "systemd 未运行: ops-platform"
    fi
    return 0
  fi
  if is_running; then
    log "运行中 (PID $(cat "$PIDFILE")), 端口 $(read_port_file)"
    log "访问地址: http://localhost:$(read_port_file)/"
  else
    log "未运行"
  fi
}

# ---- 动作：停止 ----
do_stop() {
  if systemd_active; then
    systemctl stop ops-platform 2>/dev/null && log "已停止 systemd 服务 ops-platform" || warn "systemd 停止失败（可能未运行）"
    return 0
  fi
  if ! is_running; then log "服务未运行"; return 0; fi
  local pid="$(cat "$PIDFILE")"
  kill "$pid" 2>/dev/null || true
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.3; done
  kill -9 "$pid" 2>/dev/null || true
  rm -f "$PIDFILE"
  log "服务已停止 (PID $pid)"
}

# ---- 动作：启动 ----
do_start() {
  if systemd_active; then
    log "检测到 systemd 单元 ops-platform，委派 systemctl 启动…"
    systemctl start ops-platform || die "systemd 启动失败，请检查: journalctl -u ops-platform"
    if wait_health "$(read_port_file)"; then
      log "服务已启动: http://localhost:$(read_port_file)/"
    else
      err "systemd 启动后健康检查超时，请检查: journalctl -u ops-platform"
      exit 1
    fi
    return 0
  fi

  if is_running; then
    log "服务已在运行 (PID $(cat "$PIDFILE")), 端口 $(read_port_file)"
    log "访问地址: http://localhost:$(read_port_file)/"
    exit 0
  fi

  need python3; need curl
  mkdir -p "$RT_LOG"
  cd "$APP_ROOT"
  nohup python3 -u server.py >>"$RT_LOG/server.log" 2>&1 &
  echo $! >"$PIDFILE"
  echo "$PORT" >"$PORTFILE"

  if wait_health "$PORT"; then
    log "=============================================================="
    log " 服务已启动"
    log " 访问地址:   http://localhost:$PORT/"
    log " 应用目录:   $APP_ROOT"
    log " 运行基目录: $RT_BASE"
    log " 日志文件:   $RT_LOG/server.log"
    log " 停止:       ./start.sh --stop   或   kill \$(cat $PIDFILE)"
    log " 重启/日志:  ./install.sh restart | logs"
    log "=============================================================="
  else
    err "启动后健康检查超时，最近日志："
    tail -25 "$RT_LOG/server.log" >&2 || true
    rm -f "$PIDFILE"
    exit 1
  fi
}

case "$ACTION" in
  start)  do_start;;
  stop)   do_stop;;
  status) do_status;;
esac
