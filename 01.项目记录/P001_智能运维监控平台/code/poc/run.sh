#!/usr/bin/env bash
# 一键启动：开源测试系统(testsys) + 智能运维平台(poc)，浏览器访问 http://localhost:8080
# 数据源为"真实联调采集"（config/sources.json 指向本机开源测试系统，通过 HTTP 接口接入）。
# 停止：Ctrl+C（会同时结束 testsys 与 poc）。
set -e
cd "$(dirname "$0")"

# 定位 go（优先 PATH，其次本机自装路径）
GO="$(command -v go || true)"
if [ -z "$GO" ]; then GO="/Users/loganyang/.local/go/bin/go"; fi
echo "[run] 使用 go: $GO"

echo "[run] 构建 testsys / poc ..."
"$GO" build -o bin/testsys ./cmd/testsys
"$GO" build -o bin/poc ./cmd/poc

echo "[run] 启动开源测试业务系统 (HTTP :19090, scenario=avalanche)"
./bin/testsys -addr :19090 -scenario avalanche > /tmp/postaiops_testsys.log 2>&1 &
TSYS=$!

echo "[run] 启动智能运维平台 (HTTP :8080, mode=live)"
./bin/poc -mode live -addr :8080 > /tmp/postaiops_poc.log 2>&1 &
POC=$!

cleanup(){ echo; echo "[run] 正在停止 (testsys=$TSYS poc=$POC) ..."; kill "$TSYS" "$POC" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

echo ""
echo "=================================================================="
echo "  智能运维监控平台 · 真实运行入口"
echo "  大屏：  http://localhost:8080"
echo "  联调源：http://localhost:19090/metrics  (开源测试系统 cmd/testsys)"
echo "  模型：  本地 Ollama（默认 qwen2.5-coder:7b-instruct）"
echo "  按 Ctrl+C 停止"
echo "=================================================================="
echo ""

wait "$POC"
