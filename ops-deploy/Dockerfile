# 智能运维监控平台 —— 生产镜像（一键容器化部署）
# -----------------------------------------------------------------------------
# 构建上下文必须是 ops-deploy/ 目录（内含 app/）：
#   cd ops-deploy && docker build -t ops-platform:1.0.0 .
#
# 设计要点：
#   · 零第三方依赖（默认 SQLite），仅 MySQL 后端需要 pymysql（已内置安装）。
#   · 容器内固定监听 8080；对外发布端口由 compose / docker run -p 决定。
#   · 以非 root 用户 ops 运行；运行时数据落在 /app/data（挂载卷持久化）。
#   · 健康检查复用 /api/health（绕过出网代理，本地回环探测用 python 标准库）。
# -----------------------------------------------------------------------------
FROM python:3.12-slim

# 容器内固定监听 8080；DATABASE_URL 默认 SQLite（落盘到挂载卷 /app/data）
ENV PORT=8080 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_URL="sqlite:///data/ops.db" \
    TZ=Asia/Shanghai

WORKDIR /app

# MySQL 后端驱动（SQLite 模式下不会被加载，可忽略安装告警）
RUN pip install --no-cache-dir pymysql

# 应用代码（来自打包后的 app/：server.py + service/ + web/ + db/init 等）
COPY app/ /app/

# 运行时目录（SQLite 库 / 数据湖 / 日志），以非 root 用户运行
RUN useradd -m -u 10001 -s /usr/sbin/nologin ops \
    && mkdir -p /app/data/lake /app/logs \
    && chown -R ops:ops /app

USER ops

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=5 \
  CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8080/api/health').status==200 else 1)"

CMD ["python3", "-u", "server.py"]
