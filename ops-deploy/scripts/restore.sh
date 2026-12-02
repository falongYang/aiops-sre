#!/usr/bin/env bash
# 智能运维监控平台 —— 恢复脚本
# 用法： restore.sh <backup.tar.gz> [--no-start]
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

FILE="${1:-}"
NO_START=0
for ((i=2; i<=$#; i++)); do
  case "${!i}" in
    --no-start) NO_START=1;;
  esac
done
[ -n "$FILE" ] || die "用法: restore.sh <backup.tar.gz> [--no-start]"
[ -f "$FILE" ] || die "备份文件不存在: $FILE"
[ -d "$RT_APP" ] || die "未找到安装目录: $RT_APP（请先执行 install）"

# 预检归档内容，避免恢复越界
tar -tzf "$FILE" 2>/dev/null | grep -qE '^(app/data/|\./app/data/|\.env$)' \
  || die "归档内容校验失败，可能不是本平台备份文件"

if is_running; then
  log "停止服务…"
  if systemd_active; then systemctl stop "$UNIT" 2>/dev/null || true
  else kill "$(cat "$PIDFILE")" 2>/dev/null || true
       for _ in $(seq 1 20); do is_running || break; sleep 0.3; done
  fi
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
tar -xzf "$FILE" -C "$TMP"

if [ -d "$TMP/app/data" ]; then
  rm -rf "$RT_DATA"
  mkdir -p "$(dirname "$RT_DATA")"
  mv "$TMP/app/data" "$RT_DATA"
  log "已恢复运行时数据: $RT_DATA"
fi
if [ -f "$TMP/.env" ]; then
  if [ -f "$RT_ENV" ]; then
    cp "$RT_ENV" "$RT_ENV.bak.$(ts)"
    warn "已备份现有 .env 为 $RT_ENV.bak.$(ts)"
  fi
  mv "$TMP/.env" "$RT_ENV"
  log "已恢复运行配置: $RT_ENV"
fi

if [ "$NO_START" = "0" ]; then
  log "启动服务…"
  "$SCRIPT_DIR/../install.sh" start >/dev/null 2>&1 || warn "启动失败，请手动 start"
  port="$(read_port)"
  if wait_health "$port"; then log "恢复完成且服务已健康 (:${port})"; else warn "恢复完成，但健康检查未通过，请查看日志"; fi
fi
