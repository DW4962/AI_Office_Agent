"""请求上下文中间件：生成 request_id、记录访问日志、兜底捕获未处理异常。

为什么用纯 ASGI 中间件而不是 BaseHTTPMiddleware：
- 纯 ASGI 能精确控制响应是否已开始，避免"响应已发出后再写 500"的协议错误；
- 在中间件层兜底 try/except，覆盖路由注册之外（如依赖注入、中间件内部）的异常，
  与 FastAPI 的 exception_handler 形成两层防护，确保没有异常漏网。
"""

import logging
import time
from uuid import uuid4

from starlette.datastructures import MutableHeaders

from app.errors import ErrorCode
from app.exception_handlers import error_response
from app.logging_config import request_id_var

logger = logging.getLogger("office.http")


class RequestContextMiddleware:
    """为每个 HTTP 请求注入追踪 ID，并统一记录访问/异常日志。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 优先复用上游网关传入的 X-Request-ID，便于跨服务串联。
        incoming = dict(scope.get("headers") or [])
        request_id = incoming.get(b"x-request-id", b"").decode() or uuid4().hex[:16]
        token = request_id_var.set(request_id)
        method, path = scope.get("method", ""), scope.get("path", "")
        client = (scope.get("client") or ("-", 0))[0]
        started = time.perf_counter()
        state = {"status": 500, "started": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["started"] = True
                # 响应头回传追踪 ID，前端报错时可直接提供给运维定位。
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # 兜底：任何穿透到中间件的异常都记录完整堆栈并返回统一 500。
            logger.exception("未捕获异常 %s %s client=%s", method, path, client)
            if not state["started"]:
                # 复用统一错误体：与异常处理器输出完全一致（含 code/request_id/timestamp）。
                response = error_response(500, "服务器内部错误，请稍后重试",
                                          ErrorCode.INTERNAL_ERROR, path)
                await response(scope, receive, send)
            else:
                # 响应已开始则无法再改写状态码，只记录不重发（避免损坏连接）。
                logger.critical("响应已开始后发生异常，无法返回统一错误体：%s %s", method, path)
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            # 4xx 记 warning，5xx 记 error，便于按级别筛选异常请求。
            level = logging.ERROR if state["status"] >= 500 else logging.WARNING if state["status"] >= 400 else logging.INFO
            logger.log(level, "%s %s -> %s %.1fms client=%s", method, path, state["status"], elapsed, client)
            request_id_var.reset(token)
