#!/usr/bin/env bash
# 停止由 run.sh 启动的进程（智能运维平台 + 开源测试系统）
set -e
echo "[stop] 停止 postaiops 相关进程 ..."
pkill -f "bin/poc" 2>/dev/null || true
pkill -f "bin/testsys" 2>/dev/null || true
pkill -f "cmd/poc" 2>/dev/null || true
pkill -f "cmd/testsys" 2>/dev/null || true
sleep 1
echo "[stop] 完成。若仍占用端口，可手动：lsof -ti:8080 | xargs kill ; lsof -ti:19090 | xargs kill"
