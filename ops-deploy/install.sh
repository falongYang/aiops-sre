#!/usr/bin/env bash
# =============================================================================
# 智能运维监控平台 —— 自动化部署包（安装 + 全生命周期管理）
# -----------------------------------------------------------------------------
# 适用：将平台交付到目标服务器并长期运维。零第三方依赖（默认 SQLite 模式），
#       也可选切换 MySQL 后端。支持交互式与配置文件（静默）两种部署方式。
#
# 子命令：
#   install       安装并启动（可 --config deploy.conf / --src <源码目录>）
#   start         启动服务
#   stop          停止服务
#   restart       重启服务
#   status        查看运行状态
#   logs [N]      查看最近 N 行日志（默认 50）
#   upgrade       升级应用代码（--src <新源码目录> [--version V]），自动备份后重启
#   backup        备份运行时数据 + 配置（--out DIR）
#   restore <f>   从备份归档恢复（--no-start 仅恢复不启动）
#   uninstall     卸载（停止 + 移除安装目录与 systemd 单元，需确认）
#   version       查看部署包与应用版本
#   check         环境预检 + 健康检查
#
# 示例：
#   ./install.sh install --config deploy.conf
#   ./install.sh install --src ../code PORT=8080 OPS_ADMIN_PASSWORD='New@123'
#   ./install.sh status
#   ./install.sh upgrade --src /tmp/ops-platform-new
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/common.sh
source "$SCRIPT_DIR/scripts/common.sh"

# ------------------------------------------------------------------ 默认配置（环境变量/配置文件可覆盖）
INSTALL_DIR="${INSTALL_DIR:-/opt/ops-platform}"
PORT="${PORT:-8080}"
DB_TYPE="${DB_TYPE:-sqlite}"            # sqlite | mysql
DATABASE_URL="${DATABASE_URL:-}"        # 仅 mysql 需要
OPS_ADMIN_PASSWORD="${OPS_ADMIN_PASSWORD:-}" # 覆盖初始 admin 口令（首次启动时生效）
ENABLE_SYSTEMD="${ENABLE_SYSTEMD:-auto}"  # auto | yes | no
RUN_USER="${RUN_USER:-}"                # 留空=当前用户/root
APP_SRC_OVERRIDE=""
CONFIG_FILE=""

# ------------------------------------------------------------------ 解析顶层参数
CMD="${1:-install}"; shift || true
while [ $# -gt 0 ]; do
  case "$1" in
    --config) CONFIG_FILE="$2"; shift 2;;
    --src)    APP_SRC_OVERRIDE="$2"; shift 2;;
    --version) APP_VERSION="$2"; shift 2;;
    --out)    BACKUP_OUT="$2"; shift 2;;
    --no-start) NO_START=1; shift;;
    --no-stop) NO_STOP=1; shift;;
    --yes|-y) ASSUME_YES=1; shift;;
    # 直接 KEY=VALUE 形式的覆盖（便于单行静默部署）
    PORT=*|DB_TYPE=*|DATABASE_URL=*|OPS_ADMIN_PASSWORD=*|ENABLE_SYSTEMD=*|RUN_USER=*|INSTALL_DIR=*)
      eval "$1"; shift;;
    *) break;;   # 其余位置参数（如 restore 的备份文件路径）留给子命令
  esac
done
[ -n "$APP_SRC_OVERRIDE" ] && APP_SRC="$APP_SRC_OVERRIDE"
RT_APP="$INSTALL_DIR/app"; RT_DATA="$RT_APP/data"; RT_LOG="$INSTALL_DIR/logs"
RT_ENV="$INSTALL_DIR/.env"; PIDFILE="$INSTALL_DIR/.ops.pid"

# ------------------------------------------------------------------ 配置加载
parse_config() {
  local f="$1"
  [ -f "$f" ] || return 0
  while IFS='=' read -r k v; do
    case "$k" in ''|\#*) continue;; esac
    v="${v%\"}"; v="${v#\"}"; v="${v% #*}"; v="$(echo "$v" | sed 's/ *$//')"
    case "$k" in
      INSTALL_DIR|PORT|DB_TYPE|DATABASE_URL|OPS_ADMIN_PASSWORD|ENABLE_SYSTEMD|RUN_USER)
        eval "$k=\"$v\"";;
    esac
  done < "$f"
}
if [ -n "$CONFIG_FILE" ]; then
  [ -f "$CONFIG_FILE" ] || die "配置文件不存在: $CONFIG_FILE"
  parse_config "$CONFIG_FILE"
fi

# ------------------------------------------------------------------ 预检
preflight() {
  need python3; need curl; need tar
  py_ver="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)"
  python3 - <<'PY' || die "Python 版本过低，需要 3.8 及以上（当前 $py_ver）"
import sys
sys.exit(0 if sys.version_info >= (3,8) else 1)
PY
  if [ "$DB_TYPE" = "mysql" ]; then
    if ! python3 -c 'import pymysql' 2>/dev/null; then
      warn "未检测到 pymysql（MySQL 后端所需），尝试安装…"
      pip3 install --quiet pymysql 2>/dev/null || pip install --quiet pymysql 2>/dev/null \
        || warn "自动安装 pymysql 失败，请在目标机手动执行: pip install pymysql"
    fi
  fi
}

# ------------------------------------------------------------------ 应用源码拷贝
sync_app() {
  [ -d "$APP_SRC" ] || die "应用源码目录不存在: $APP_SRC"
  mkdir -p "$RT_APP"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude='/data' --exclude='__pycache__' --exclude='*.pyc' --exclude='._*' \
      --exclude='.genie' --exclude='.ops.*' \
      --exclude='docker-compose.yml' --exclude='docker-compose.dataflow.yml' \
      --exclude='Dockerfile' --exclude='.dockerignore' --exclude='DOCKER部署说明.md' \
      "$APP_SRC/" "$RT_APP/"
  else
    cp -Rf "$APP_SRC/service" "$RT_APP/" 2>/dev/null || true
    cp -Rf "$APP_SRC/web" "$RT_APP/" 2>/dev/null || true
    cp -f "$APP_SRC/server.py" "$APP_SRC/requirements.txt" "$RT_APP/" 2>/dev/null || true
  fi
  mkdir -p "$RT_DATA" "$RT_LOG"
  find "$RT_APP" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
}

# ------------------------------------------------------------------ 写入运行配置 .env
write_env() {
  {
    echo "# 智能运维监控平台运行配置（由部署脚本生成，可手动修改后重启生效）"
    echo "PORT=$PORT"
    [ "$DB_TYPE" = "mysql" ] && [ -n "$DATABASE_URL" ] && echo "DATABASE_URL=$DATABASE_URL"
    [ -n "$OPS_ADMIN_PASSWORD" ] && echo "OPS_ADMIN_PASSWORD=$OPS_ADMIN_PASSWORD"
  } > "$RT_ENV"
}

# ------------------------------------------------------------------ MySQL 建库（可选）
ensure_mysql_db() {
  [ "$DB_TYPE" = "mysql" ] || return 0
  [ -n "$DATABASE_URL" ] || die "DB_TYPE=mysql 时必须提供 DATABASE_URL"
  # 解析 mysql://user:pass@host:port/db
  local auth="${DATABASE_URL#mysql://}"; local db="${auth##*/}"; local hp="${auth%/*}"
  local user="${hp%%:*}"; local rest="${hp#*:}"; local pw="${rest%%@*}"; local hostport="${rest#*@}"
  if have mysql; then
    log "尝试创建 MySQL 数据库 $db（若已存在则跳过）…"
    mysql -h "${hostport%:*}" -P "${hostport##*:}" -u "$user" -p"$pw" \
      -e "CREATE DATABASE IF NOT EXISTS \`$db\` CHARACTER SET utf8mb4;" 2>/dev/null \
      && log "MySQL 数据库就绪: $db" \
      || warn "自动建库失败（可能无权限），请 DBA 预先创建数据库 '$db' 后重试"
  else
    warn "未检测到 mysql 客户端，跳过自动建库；请确认数据库 '$db' 已存在"
  fi
}

# ------------------------------------------------------------------ systemd
write_systemd() {
  local unit="/etc/systemd/system/$UNIT.service"
  local runuser="${RUN_USER:-root}"
  cat > "$unit" <<EOF
[Unit]
Description=Intelligent Ops Monitoring Platform
After=network.target

[Service]
Type=simple
WorkingDirectory=$RT_APP
EnvironmentFile=$RT_ENV
ExecStart=/usr/bin/env python3 -u server.py
Restart=on-failure
RestartSec=5
User=$runuser
StandardOutput=append:$RT_LOG/server.log
StandardError=append:$RT_LOG/server.log

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable "$UNIT"
  systemctl restart "$UNIT"
}

# ------------------------------------------------------------------ 启动 / 停止
do_start() {
  [ -d "$RT_APP" ] || die "未找到安装目录: $RT_APP（请先 install）"
  if is_running; then log "服务已在运行 (PID $(cat "$PIDFILE"))"; return 0; fi
  if systemd_active; then
    systemctl start "$UNIT" && log "已通过 systemd 启动 $UNIT" || die "systemd 启动失败"
    return 0
  fi
  load_env
  cd "$RT_APP"
  set -a; [ -f "$RT_ENV" ] && . "$RT_ENV"; set +a
  : "${PORT:=8080}"
  mkdir -p "$RT_LOG"
  nohup python3 -u server.py >>"$RT_LOG/server.log" 2>&1 &
  echo $! >"$PIDFILE"
  echo "$PORT" >"$INSTALL_DIR/.ops.port"
  if wait_health "$PORT"; then
    log "服务已启动: http://localhost:$PORT/  (PID $(cat "$PIDFILE"))"
  else
    err "启动后健康检查超时，最近日志："; tail -25 "$RT_LOG/server.log" >&2; exit 1
  fi
}

do_stop() {
  if systemd_active; then systemctl stop "$UNIT" 2>/dev/null && log "已停止 systemd 服务"; return 0; fi
  if ! is_running; then log "服务未运行"; return 0; fi
  local pid="$(cat "$PIDFILE")"
  kill "$pid" 2>/dev/null || true
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.3; done
  kill -9 "$pid" 2>/dev/null || true
  rm -f "$PIDFILE"
  log "服务已停止"
}

do_status() {
  load_env
  if systemd_active; then
    if systemctl is-active --quiet "$UNIT"; then log "systemd 运行中: $UNIT ($(read_port))"; else log "systemd 未运行: $UNIT"; fi
    return 0
  fi
  if is_running; then log "运行中 (PID $(cat "$PIDFILE")), 端口 $(read_port)"; else log "未运行"; fi
}

do_logs() {
  local n="${1:-50}"
  local f="$RT_LOG/server.log"
  [ -f "$f" ] && tail -n "$n" "$f" || err "无日志文件: $f"
}

# ------------------------------------------------------------------ 安装
do_install() {
  log "开始安装智能运维监控平台"
  preflight
  [ -n "$APP_SRC" ] || die "无法确定应用源码目录（请 --src 指定，或将打包后的 app/ 置于部署包内）"
  mkdir -p "$INSTALL_DIR"
  sync_app
  write_env
  ensure_mysql_db
  # 是否注册 systemd
  local use_sysd=0
  if [ "$ENABLE_SYSTEMD" = "yes" ]; then use_sysd=1
  elif [ "$ENABLE_SYSTEMD" = "auto" ]; then
    if have systemctl && [ "$(id -u)" = "0" ]; then use_sysd=1; fi
  fi
  if [ "$use_sysd" = "1" ]; then
    log "注册 systemd 服务…"
    write_systemd
    if systemctl is-active --quiet "$UNIT"; then
      log "systemd 服务已启动"; return 0
    fi
    err "systemd 启动失败，请检查: journalctl -u $UNIT"
    tail -25 "$RT_LOG/server.log" >&2 2>/dev/null || true
    exit 1
  else
    do_start
  fi
  port="$(read_port)"
  log "=============================================================="
  log " 安装完成： http://localhost:$port/"
  log " 管理员:    admin / ${OPS_ADMIN_PASSWORD:-Admin@123}"
  log " 安装目录:  $INSTALL_DIR"
  log " 管理命令:  $SCRIPT_DIR/install.sh {start|stop|restart|status|logs|backup|restore|upgrade|uninstall}"
  log "=============================================================="
}

# ------------------------------------------------------------------ 升级
do_upgrade() {
  [ -n "$APP_SRC" ] || die "升级需指定 --src <新源码目录>"
  [ -d "$RT_APP" ] || die "未找到安装目录: $RT_APP（请先 install）"
  # 升级前自动备份
  log "升级前自动备份…"
  local bo="${BACKUP_OUT:-$INSTALL_DIR/backups}"
  BACKUP_OUT="$bo" NO_STOP=0 \
    "$SCRIPT_DIR/scripts/backup.sh" --out "$bo" >/dev/null 2>&1 || warn "自动备份失败，继续升级"
  do_stop 2>/dev/null || true
  sync_app
  log "应用代码已更新（运行时数据 data/ 与配置 .env 已保留）"
  do_start
  log "升级完成"
}

# ------------------------------------------------------------------ 卸载
do_uninstall() {
  [ -d "$INSTALL_DIR" ] || die "未找到安装目录: $INSTALL_DIR"
  if [ "${ASSUME_YES:-0}" != "1" ]; then
    read -r -p "确认卸载并删除 $INSTALL_DIR ？[y/N] " ans
    case "$ans" in y|Y) ;; *) log "已取消"; exit 0;; esac
  fi
  do_stop 2>/dev/null || true
  if systemd_active; then
    systemctl disable "$UNIT" 2>/dev/null || true
    systemctl stop "$UNIT" 2>/dev/null || true
    rm -f "/etc/systemd/system/$UNIT.service"
    systemctl daemon-reload 2>/dev/null || true
    log "已移除 systemd 单元"
  fi
  rm -rf "$INSTALL_DIR"
  log "已卸载，安装目录已删除: $INSTALL_DIR"
}

# ------------------------------------------------------------------ 版本
do_version() {
  local pkg="$(cat "$PKG_DIR/VERSION" 2>/dev/null || echo '?')"
  log "部署包版本: $pkg"
  if [ -f "$RT_APP/server.py" ]; then
    log "应用目录:   $RT_APP"
    log "安装状态:   已安装"
  else
    log "安装状态:   尚未安装（请执行 install）"
  fi
}

# ------------------------------------------------------------------ 主分派
case "$CMD" in
  install)   do_install;;
  start)     do_start;;
  stop)      do_stop;;
  restart)   do_stop; do_start;;
  status)    do_status;;
  logs)      shift || true; do_logs "${1:-50}";;
  upgrade)   do_upgrade;;
  backup)    BACKUP_OUT="${BACKUP_OUT:-$INSTALL_DIR/backups}" \
              "$SCRIPT_DIR/scripts/backup.sh" ${BACKUP_OUT:+--out "$BACKUP_OUT"} ${NO_STOP:+--no-stop};;
  restore)   "$SCRIPT_DIR/scripts/restore.sh" "$@" ${NO_START:+--no-start};;
  uninstall) do_uninstall;;
  version)   do_version;;
  check)     preflight; do_status; "$SCRIPT_DIR/scripts/healthcheck.sh" --port "$(read_port)";;
  *) err "未知命令: $CMD"; sed -n '3,30p' "${BASH_SOURCE[0]}"; exit 1;;
esac
