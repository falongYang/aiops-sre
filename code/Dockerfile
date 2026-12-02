# 智能运维监控平台 - 生产镜像
# 仅依赖 Python 标准库 + pymysql（MySQL 后端）；默认亦可纯 SQLite 运行（离线）。
FROM python:3.12-slim

WORKDIR /app

# 安装 MySQL 驱动（Docker 内使用 MySQL 持久化；保留 SQLite 作为离线回退）
RUN pip install --no-cache-dir pymysql

# 复制服务代码（本目录即 code/）
COPY . /app/

# 运行时数据目录（湖仓文件落盘）
RUN mkdir -p /app/data/lake

EXPOSE 8080

# 通过环境变量 DATABASE_URL 选择持久化后端：
#   mysql://root:ops123456@mysql:3306/ops   （容器编排默认）
#   sqlite:///data/ops.db                   （离线/单机回退）
ENV PORT=8080
ENV DATABASE_URL="mysql://root:ops123456@mysql:3306/ops"

CMD ["python3", "server.py"]
