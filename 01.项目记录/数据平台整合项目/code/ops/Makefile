# DevOps E012 · 运行/演示 Makefile（位于 code/ops）
# 目标均为相对路径，统一在 code/ 根下执行。
# 示例： make build  /  make run  /  make observe  /  make web  /  make stop

ROOT      := $(abspath ..)
SERVICE   := $(ROOT)/service
BIN       := $(ROOT)/bin/service
PORT      ?= 8080
API_KEY   ?= demo-key
PID       := /tmp/dp_service.pid

.PHONY: all build start stop test observe web clean

all: build

## build: 构建数据服务层（纯标准库 Go）
build:
	cd $(ROOT) && go build -o $(BIN) ./service

## start: 后台启动 API 网关
start: build
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then \
		echo "服务已在运行 pid $$(cat $(PID))"; \
	else \
		PORT=$(PORT) API_KEY=$(API_KEY) $(BIN) >/tmp/dp_service.log 2>&1 & echo $$! > $(PID); \
		sleep 2; echo "服务已启动 pid $$(cat $(PID)) -> http://localhost:$(PORT)"; \
	fi

## test: 冒烟测试（指标 API 自检）
test: start
	@curl -fsS "http://localhost:$(PORT)/api/v1/metrics/alert_top10?apikey=$(API_KEY)" | head -c 300; echo
	@curl -fsS "http://localhost:$(PORT)/api/v1/metrics/dept_health?apikey=$(API_KEY)"   | head -c 200; echo

## observe: 运行可观测采集（新鲜度/质量/失败率/成本）
observe:
	@bash $(ROOT)/ops/observability/collect_metrics.sh

## web: 打开前端大屏（离线静态示例）
web:
	@if command -v open >/dev/null 2>&1; then open $(ROOT)/web/dashboard.html; \
	elif command -v xdg-open >/dev/null 2>&1; then xdg-open $(ROOT)/web/dashboard.html; \
	else echo "请手动打开：$(ROOT)/web/dashboard.html"; fi

## stop: 停止后台服务
stop:
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then kill $$(cat $(PID)) && echo "已停止服务"; fi
	@rm -f $(PID)

## clean: 清理构建产物
clean: stop
	@rm -rf $(ROOT)/bin
