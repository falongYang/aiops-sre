#!/usr/bin/env bash
# 智能运维监控平台 —— 备份脚本
# 用法： backup.sh [--out DIR] [--no-stop]
# 产出： $OUT/ops-backup-<时间戳>.tar.gz （含运行时 data/ 与配置 .env）
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

OUT="${INSTALL_DIR}/backups"
NO_STOP=0
for ((i=1; i<=$#; i++)); do
  case "${!i}" in
    --out) ((i++)); OUT="${!i}";;
    --no-stop) NO_STOP=1;;
  esac
done

[ -d "$RT_APP" ] || die "未找到安装目录: $RT_APP（请先执行 install）"
mkdir -p "$OUT"

was_running=0
if is_running; then was_running=1; fi

if [ "$NO_STOP" = "0" ]; then
  if [ "$was_running" = "1" ]; then
    log "停止服务以进行一致性备份…"
    if systemd_active; then systemctl stop "$UNIT" 2>/dev/null || true
    else kill "$(cat "$PIDFILE")" 2>/dev/null || true
         for _ in $(seq 1 20); do is_running || break; sleep 0.3; done
    fi
  fi
fi

ARCHIVE="$OUT/ops-backup-$(ts).tar.gz"
# 仅备份运行时数据 + 运行配置；应用代码通过升级流程管理，不进备份
tar -czf "$ARCHIVE" -C "$INSTALL_DIR" app/data .env 2>/dev/null \
  && log "已生成备份: $ARCHIVE" \
  || die "备份失败"

if [ "$NO_STOP" = "0" ] && [ "$was_running" = "1" ]; then
  log "重启服务…"
  "$SCRIPT_DIR/../install.sh" start >/dev/null 2>&1 || warn "重启失败，请手动 start"
fi

echo "$ARCHIVE"
