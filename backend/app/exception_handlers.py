"""全局异常处理器：把各类异常统一转换为标准错误响应。

覆盖场景：
1. 业务自定义异常 AppError（含 404/409/422 细分码）；
2. FastAPI HTTPException（现有路由大量使用，保持兼容）；
3. 请求参数校验失败 RequestValidationError（422）；
4. 框架级 404/405 等 StarletteHTTPException；
5. 其余未预料的 Exception（500，记录完整堆栈）。

统一响应结构：{code, message, detail, request_id, path}
detail 与 message 相同，兼容前端既有 response.data.detail 的读取方式。
"""

import logging
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import AppError, ErrorCode
from app.logging_config import request_id_var

logger = logging.getLogger("office.errors")

# HTTP 状态 → 默认错误码：没有显式指定 code 时按状态归类。
_STATE_CODE = {
    400: ErrorCode.BAD_REQUEST, 401: ErrorCode.UNAUTHORIZED, 403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND, 405: ErrorCode.METHOD_NOT_ALLOWED, 409: ErrorCode.CONFLICT,
    422: ErrorCode.VALIDATION_ERROR, 429: ErrorCode.RATE_LIMITED,
}


def error_response(status_code: int, message: str, code: ErrorCode | str,
                   path: str, errors: list | None = None) -> JSONResponse:
    """构造统一错误响应；request_id 从请求上下文取，便于与日志对应。"""
    request_id = request_id_var.get()
    body = {"code": code.value if isinstance(code, ErrorCode) else code,
            "message": message, "detail": message,
            "request_id": request_id, "path": path,
            "timestamp": datetime.now(timezone.utc).isoformat()}
    if errors:
        body["errors"] = errors
    return JSONResponse(status_code=status_code, content=body,
                        headers={"X-Request-ID": request_id})


def register_exception_handlers(app: FastAPI):
    """把处理器注册到应用；单独成函数便于测试复用。"""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        # 业务异常只记 warning（可预期、不需堆栈），并带上业务上下文。
        logger.warning("业务异常 %s %s code=%s context=%s",
                       request.method, request.url.path, exc.code.value, exc.context or "-")
        return error_response(exc.status_code, exc.message, exc.code, request.url.path)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        # 只保留前端能展示的字段，避免把 pydantic 内部对象序列化进响应。
        errors = [{"field": ".".join(str(x) for x in item.get("loc", [])[1:]),
                   "message": item.get("msg", "参数不合法")} for item in exc.errors()]
        first = errors[0]["message"] if errors else "请求参数不合法"
        logger.warning("参数校验失败 %s %s errors=%s", request.method, request.url.path, errors)
        return error_response(422, f"请求参数不合法：{first}", ErrorCode.VALIDATION_ERROR,
                              request.url.path, errors)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException):
        # 兼容现有路由抛出的 HTTPException：detail 原样作为 message。
        message = exc.detail if isinstance(exc.detail, str) else "请求处理失败"
        code = _STATE_CODE.get(exc.status_code, ErrorCode.BAD_REQUEST)
        if exc.status_code >= 500:
            logger.error("HTTP 异常 %s %s status=%s detail=%s",
                         request.method, request.url.path, exc.status_code, message)
        else:
            logger.warning("HTTP 异常 %s %s status=%s detail=%s",
                           request.method, request.url.path, exc.status_code, message)
        return error_response(exc.status_code, message, code, request.url.path)

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception):
        # 未预料异常：记录完整堆栈（exc_info），对外只返回通用文案，不泄漏内部细节。
        logger.exception("未处理异常 %s %s", request.method, request.url.path)
        return error_response(500, "服务器内部错误，请稍后重试", ErrorCode.INTERNAL_ERROR,
                              request.url.path)
