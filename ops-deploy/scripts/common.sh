#!/usr/bin/env bash
# 智能运维监控平台 —— 部署包公共函数库
# 由 install.sh 在使用前 source。
#
# 约定：
#   PKG_DIR     部署包根目录（install.sh 所在目录）
#   APP_SRC     应用源码目录（打包后为 $PKG_DIR/app；开发态可指向 ../code）
#   INSTALL_DIR 目标安装目录（默认 /opt/ops-platform）
#   RT_APP      $INSTALL_DIR/app      （应用代码）
#   RT_DATA     $INSTALL_DIR/app/data （运行时数据：SQLite / 数据湖 / 样例）
#   RT_LOG      $INSTALL_DIR/logs      （运行日志）
#   RT_ENV      $INSTALL_DIR/.env      （运行环境配置）
#   PIDFILE     $INSTALL_DIR/.ops.pid
#   UNIT        systemd 服务名 ops-platform

# ---- 颜色与日志 ----
if [ -t 1 ]; then
  C_OK=$'\033[32m'; C_WARN=$'\033[33m'; C_ERR=$'\033[31m'; C_DIM=$'\033[2m'; C_RST=$'\033[0m'
else
  C_OK=""; C_WARN=""; C_ERR=""; C_DIM=""; C_RST=""
fi
log()  { printf '%s[ops-deploy]%s %s\n' "$C_OK" "$C_RST" "$*"; }
warn() { printf '%s[ops-deploy]%s %s\n' "$C_WARN" "$C_RST" "$*" >&2; }
err()  { printf '%s[ops-deploy]%s %s\n' "$C_ERR" "$C_RST" "$*" >&2; }
die()  { err "$*"; exit 1; }

# ---- 路径解析 ----
PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_SRC="${APP_SRC:-}"
if [ -z "$APP_SRC" ] && [ -d "$PKG_DIR/app" ]; then
  APP_SRC="$PKG_DIR/app"
elif [ -z "$APP_SRC" ] && [ -d "$PKG_DIR/../code" ]; then
  APP_SRC="$PKG_DIR/../code"
fi
INSTALL_DIR="${INSTALL_DIR:-/opt/ops-platform}"
RT_APP="$INSTALL_DIR/app"
RT_DATA="$RT_APP/data"
RT_LOG="$INSTALL_DIR/logs"
RT_ENV="$INSTALL_DIR/.env"
PIDFILE="$INSTALL_DIR/.ops.pid"
UNIT="ops-platform"

# ---- 工具检测 ----
have() { command -v "$1" >/dev/null 2>&1; }
need() { have "$1" || die "缺少必要命令: $1，请先安装后重试"; }

# ---- 读取安装目录下的 .env（若存在）----
load_env() {
  [ -f "$RT_ENV" ] || return 0
  # 仅导出 KEY=VALUE 形式、不含 export 前缀的行
  while IFS='=' read -r k v; do
    case "$k" in
      ''|\#*) continue;;
    esac
    v="${v%\"}"; v="${v#\"}"
    export "$k=$v"
  done < "$RT_ENV"
}

# ---- 读取已写入安装目录的端口 ----
read_port() {
  load_env
  echo "${PORT:-8080}"
}

# ---- 进程是否存活 ----
is_running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; }

# ---- systemd 是否可用且本单元已注册 ----
systemd_active() {
  have systemctl || return 1
  systemctl cat "$UNIT.service" >/dev/null 2>&1 || return 1
  return 0
}

# ---- 生成时间戳 ----
ts() { date +%Y%m%d-%H%M%S; }

# ---- 等待健康检查（绕过可能的出网 http(s)_proxy，避免误伤本地探测）----
wait_health() {
  local port="$1" tries="${2:-50}" i
  for ((i=1; i<=tries; i++)); do
    if env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
         curl -sf "http://localhost:${port}/api/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.4
  done
  return 1
}
