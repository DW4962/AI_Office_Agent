"""统一日志系统：分级输出、请求上下文注入、滚动文件持久化。

设计要点：
- 业务代码统一通过 get_logger("模块名") 获取 logger，避免裸 print；
- request_id 放在 ContextVar：同一次请求内任何层级的日志都能带上它，便于串联排查；
- 控制台 + RotatingFileHandler 双通道：开发时看终端，线上可在 data/logs/ 追溯；
- Python 标准库没有 FATAL 级别，FATAL 等价于 CRITICAL(50)，用 logger.critical 记录致命错误。
"""

import logging
import sys
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config import LOG_DIR, settings

# 请求级追踪 ID：由 RequestContextMiddleware 在请求入口设置。
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | req=%(request_id)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class RequestIdFilter(logging.Filter):
    """把当前请求的 request_id 注入日志记录，未在请求上下文时显示 '-'。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def configure_logging(log_dir: Path | str | None = None, level: str | None = None,
                      force: bool = False) -> logging.Logger:
    """初始化根业务 logger（幂等）。

    log_dir 可覆盖（测试用临时目录）；force=True 时重建 handler，
    便于测试在不同目录间切换而不重复叠加输出。
    """
    target_dir = Path(log_dir or LOG_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("office")
    if logger.handlers and not force:
        return logger

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(getattr(logging, (level or settings.log_level).upper(), logging.INFO))
    logger.propagate = False

    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    request_filter = RequestIdFilter()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    console.addFilter(request_filter)

    # 滚动持久化：单文件 5MB，保留 5 个历史文件，UTF-8 保证中文日志可读。
    file_handler = RotatingFileHandler(target_dir / "app.log", maxBytes=5 * 1024 * 1024,
                                       backupCount=5, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.addFilter(request_filter)

    logger.addHandler(console)
    logger.addHandler(file_handler)
    return logger


def get_logger(name: str) -> logging.Logger:
    """获取业务子 logger；未初始化时自动初始化，避免调用方漏配。"""
    if not logging.getLogger("office").handlers:
        configure_logging()
    return logging.getLogger(f"office.{name}")
