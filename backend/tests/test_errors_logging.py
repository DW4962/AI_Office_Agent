"""全局异常处理与统一日志测试。

覆盖：框架 404/405、业务 HTTPException、参数校验 422、自定义 AppError、
未预料异常 500、request_id 透传、日志分级与持久化内容。
"""

from fastapi.testclient import TestClient

from app.main import app
from app.errors import AppError, ErrorCode


# 仅在测试进程内注册的演示路由，用于验证业务异常与未捕获异常的统一出口。
@app.get("/api/__test_app_error")
def _test_app_error():
    raise AppError("演示业务异常", status_code=404, code=ErrorCode.TASK_NOT_FOUND)


@app.get("/api/__test_boom")
def _test_boom():
    raise RuntimeError("模拟未捕获异常")


def _assert_error_body(body: dict, status: int):
    """标准错误体必须包含统一字段，且 detail 与 message 一致（兼容前端旧读法）。"""
    assert body["code"]
    assert body["message"]
    assert body["detail"] == body["message"]
    assert body["request_id"]
    assert body["path"]
    assert body["timestamp"]


def test_unknown_route_returns_standard_404(isolated_env, client):
    resp = client.get("/api/__not_exist")
    assert resp.status_code == 404
    _assert_error_body(resp.json(), 404)
    assert resp.headers.get("X-Request-ID")


def test_method_not_allowed_returns_standard_405(isolated_env, client):
    resp = client.request("DELETE", "/health")
    assert resp.status_code == 405
    _assert_error_body(resp.json(), 405)


def test_business_http_exception_maps_to_code(isolated_env, client):
    resp = client.get("/api/tasks/not-exist")
    assert resp.status_code == 404
    body = resp.json()
    _assert_error_body(body, 404)
    assert body["code"] == "NOT_FOUND"


def test_validation_error_returns_422_with_fields(isolated_env, client):
    # 缺少必填 prompt 字段 → RequestValidationError。
    resp = client.post("/api/tasks", data={})
    assert resp.status_code == 422
    body = resp.json()
    _assert_error_body(body, 422)
    assert body["code"] == "VALIDATION_ERROR"
    assert body["errors"] and "field" in body["errors"][0]


def test_custom_app_error_uses_declared_code(isolated_env, client):
    resp = client.get("/api/__test_app_error")
    assert resp.status_code == 404
    body = resp.json()
    _assert_error_body(body, 404)
    assert body["code"] == "TASK_NOT_FOUND"


def test_unhandled_exception_returns_generic_500(isolated_env, isolated_logs):
    # raise_server_exceptions=False：让异常走全局处理器而不是被测试客户端重新抛出。
    with TestClient(app, raise_server_exceptions=False) as test_client:
        resp = test_client.get("/api/__test_boom")
    assert resp.status_code == 500
    body = resp.json()
    _assert_error_body(body, 500)
    assert body["code"] == "INTERNAL_ERROR"
    # 不泄漏内部异常细节。
    assert "RuntimeError" not in body["message"]
    # 日志必须记录完整堆栈与追踪 ID。
    # 路由内未捕获异常会穿透到请求上下文中间件，由中间件兜底记录。
    log_text = (isolated_logs / "app.log").read_text(encoding="utf-8")
    assert "未捕获异常" in log_text
    assert "RuntimeError" in log_text and "Traceback" in log_text
    assert f"req={body['request_id']}" in log_text


def test_request_id_is_honored_and_echoed(isolated_env, client):
    resp = client.get("/api/conversations", headers={"X-Request-ID": "trace-abc-123"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "trace-abc-123"


def test_log_levels_and_persistence(isolated_logs):
    """分级日志（debug/info/warning/error/critical=FATAL）全部落入滚动文件。"""
    from app.logging_config import get_logger, request_id_var

    logger = get_logger("test")
    token = request_id_var.set("log-check")
    try:
        logger.debug("调试信息")
        logger.info("普通信息")
        logger.warning("告警信息")
        logger.error("错误信息")
        logger.critical("致命信息")
    finally:
        request_id_var.reset(token)

    text = (isolated_logs / "app.log").read_text(encoding="utf-8")
    for level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        assert level in text
    assert "致命信息" in text
    # 日志行带请求上下文，可追溯到具体请求。
    assert "req=log-check" in text
    assert "office.test" in text
