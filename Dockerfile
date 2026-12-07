# 单容器镜像：阶段 1 构建前端静态资源，阶段 2 由 uvicorn 同时提供 API 与前端页面。
# 不使用 `# syntax=docker/dockerfile:1`：该指令会让 BuildKit 先去 Docker Hub 拉取前端镜像，
# 国内网络下常因 registry-1.docker.io 不可达导致构建失败。当前写法只用内置前端支持的语法。

# 基础镜像可通过 build-arg 换成镜像加速器地址（默认官方地址）。
# 例：docker build --build-arg NODE_IMAGE=docker.m.daocloud.io/library/node:20-alpine -t ai-office-agent:latest .
ARG NODE_IMAGE=node:20-alpine
ARG PYTHON_IMAGE=python:3.11-slim

# ---------- 阶段 1：构建前端 ----------
FROM ${NODE_IMAGE} AS web
WORKDIR /web
# 先只拷贝依赖清单，依赖不变时可复用缓存层。
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- 阶段 2：运行后端 ----------
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    FRONTEND_DIST=/app/frontend/dist

WORKDIR /app

# 依赖层独立拷贝，业务代码改动不会触发重新安装依赖。
# 默认走国内镜像源，网络环境不同可用 --build-arg PIP_INDEX_URL=... 覆盖。
# pip 缓存挂载到 BuildKit 缓存：中断或重试时可复用已下载的包，不必从头再来。
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
COPY backend/requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --default-timeout=120 --retries=5 -i "$PIP_INDEX_URL" -r requirements.txt

# 后端代码：镜像内路径为 /app/app/main.py，与 uvicorn 启动参数保持一致。
COPY backend/ ./
# 前端构建产物：/app/frontend/dist，与上面的 FRONTEND_DIST 对应。
COPY --from=web /web/dist ./frontend/dist

# 业务库、checkpoint、日志、上传与成果文件都落在 /app/data，挂载卷可持久化。
VOLUME ["/app/data"]

EXPOSE 8000

# 健康检查用镜像自带的 Python 发请求，避免额外 apt 安装 curl 依赖外网源。
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4).status==200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

