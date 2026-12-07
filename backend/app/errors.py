"""统一错误码与业务自定义异常。

约定：所有对外错误响应都使用同一结构——
{code, message, detail, request_id, path, timestamp}
其中 detail 与 message 相同，兼容前端既有的 reading 习惯（response.data.detail）。
"""

from enum import Enum


class ErrorCode(str, Enum):
    """错误码枚举：前端可据此做分支处理，不再依赖中文文案匹配。"""
    BAD_REQUEST = "BAD_REQUEST"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    CONFLICT = "CONFLICT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    # 业务域细分
    TASK_NOT_FOUND = "TASK_NOT_FOUND"
    CONVERSATION_NOT_FOUND = "CONVERSATION_NOT_FOUND"
    TASK_BUSY = "TASK_BUSY"
    APPROVAL_INVALID = "APPROVAL_INVALID"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    FILE_OPERATION_ERROR = "FILE_OPERATION_ERROR"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"


class AppError(Exception):
    """业务异常基类：携带 HTTP 状态码、错误码与可安全展示给用户的消息。

    与技术异常（数据库错误、第三方超时）区分开：本异常的消息可以直接返回给前端，
    技术异常的统一由全局处理器兜底为 INTERNAL_ERROR，避免泄漏内部细节。
    """
    status_code = 400
    code = ErrorCode.BAD_REQUEST

    def __init__(self, message: str, *, status_code: int | None = None,
                 code: ErrorCode | None = None, context: dict | None = None):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        # context 只写日志，不返回前端（可能含内部标识）。
        self.context = context or {}


class NotFoundError(AppError):
    status_code = 404
    code = ErrorCode.NOT_FOUND


class ConflictError(AppError):
    status_code = 409
    code = ErrorCode.CONFLICT


class ValidationError(AppError):
    status_code = 422
    code = ErrorCode.VALIDATION_ERROR


class InternalError(AppError):
    status_code = 500
    code = ErrorCode.INTERNAL_ERROR
