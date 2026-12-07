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
          curl -fsS -m 5 "$endpoint" 2>/dev/null || true)"
if [ -z "$body" ]; then
  [ "$JSON" = "1" ] && echo '{"ok":false,"error":"no response"}' || echo "UNHEALTHY (no response on :$PORT)"
  exit 1
fi

python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    if not isinstance(data, dict) or data.get("status") != "ok":
        raise ValueError("unexpected health status")
except (ValueError, TypeError):
    print(json.dumps({"ok": False, "error": "invalid health response"}) if sys.argv[2] == "1" else "UNHEALTHY (invalid health response)")
    sys.exit(1)
print(json.dumps({"ok": True, "port": int(sys.argv[1]), "data": data}) if sys.argv[2] == "1" else "HEALTHY :" + sys.argv[1])
' "$PORT" "$JSON" <<<"$body"
