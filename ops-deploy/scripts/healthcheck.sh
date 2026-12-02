#!/usr/bin/env bash
# 智能运维监控平台 —— 健康检查脚本
# 用法： healthcheck.sh [--port N] [--json]
# 退出码：0=健康，1=异常
set -euo pipefail
PORT="${PORT:-8080}"
JSON=0
for ((i=1; i<=$#; i++)); do
  case "${!i}" in
    --port) ((i++)); PORT="${!i}";;
    --json) JSON=1;;
  esac
done

endpoint="http://localhost:${PORT}/api/health"
if ! command -v curl >/dev/null 2>&1; then
  echo '{"ok":false,"error":"curl 不可用"}'; exit 1
fi

body="$(env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
          curl -s -m 5 "$endpoint" 2>/dev/null || true)"
if [ -z "$body" ]; then
  [ "$JSON" = "1" ] && echo '{"ok":false,"error":"no response"}' || echo "UNHEALTHY (no response on :$PORT)"
  exit 1
fi

if [ "$JSON" = "1" ]; then
  printf '{"ok":true,"port":%s,"data":%s}\n' "$PORT" "$body"
else
  echo "HEALTHY :$PORT -> $body"
fi
exit 0
