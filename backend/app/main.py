"""FastAPI 应用入口：创建应用、配置跨域、挂载路由、启动时初始化数据库。"""

import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from app.config import settings
from app.database import init_db
from app.api.routes import router
from app.logging_config import configure_logging
from app.middleware import RequestContextMiddleware
from app.exception_handlers import register_exception_handlers

# 日志必须在应用创建前初始化，保证启动过程与异常处理器都能拿到已配置的 logger。
configure_logging()

# 服务启动时间：/health 用它计算运行时长。
STARTED_AT = time.time()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 应用启动时建表（幂等），保证首次运行即可用。
    init_db()
    yield


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)

# 全局异常处理器：业务异常/参数校验/框架 404-405/未预料异常统一为标准错误体。
register_exception_handlers(app)

# 请求上下文中间件：注入 request_id、记录访问日志、兜底捕获未处理异常。
app.add_middleware(RequestContextMiddleware)

# 响应压缩：前端 JS/CSS 体积较大，gzip 后约缩小到 1/3，弱网/隧道访问时加载明显更快。
# Starlette 默认排除 text/event-stream，不会影响 SSE 实时事件流。
app.add_middleware(GZipMiddleware, minimum_size=1024)

# 跨域配置：允许前端开发服务器（默认 5173 端口）访问本后端接口。
# allow_methods / allow_headers 用 "*" 表示放行所有方法与请求头。
# 注意添加顺序：后添加的中间件在最外层，保证错误响应也带 CORS 头。
app.add_middleware(CORSMiddleware, allow_origins=[settings.frontend_origin, "http://127.0.0.1:5173"],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

# 把所有 /api 前缀的业务路由注册到应用上。
app.include_router(router)


@app.get("/health")
def health():
    # 健康检查：存活状态、运行模式、版本与服务启动时长，便于前端与运维判断环境。
    uptime = int(time.time() - STARTED_AT)
    return {"status": "ok", "mode": settings.agent_mode, "version": app.version,
            "uptime_seconds": uptime, "continuous_conversation": True,
            "hitl_approval": True}


# ---------- 前端静态托管（仅容器镜像启用） ----------
# 本地开发时页面由 Vite（5173）提供，后端只负责 API；镜像里设置 FRONTEND_DIST 指向
# 前端构建产物，由同一个 uvicorn 进程对外提供完整站点，无需额外 nginx。
# 用环境变量门控而非无条件挂载：避免本地已存在 frontend/dist 时 catch-all 路由
# 把未命中的 API 路径也返回 index.html，破坏接口 404 语义与测试断言。
FRONTEND_DIST = os.getenv("FRONTEND_DIST", "")

if FRONTEND_DIST and (Path(FRONTEND_DIST) / "index.html").is_file():
    dist_dir = Path(FRONTEND_DIST).resolve()
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        # /api 下未命中的路径仍按接口语义返回 404，不能被前端页面吞掉。
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        target = (dist_dir / full_path).resolve()
        # 只放行 dist 目录内的真实文件，其余路径交给前端路由回退 index.html。
        if full_path and dist_dir in target.parents and target.is_file():
            return FileResponse(target)
        return FileResponse(dist_dir / "index.html")