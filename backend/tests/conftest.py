"""测试环境隔离：临时数据库 + 临时文件目录 + 强制 demo 模式。

- 数据库指向 tmp_path 下的临时 SQLite，测试互不干扰、不碰真实 data/office_agent.sqlite3；
- OUTPUT_DIR / UPLOAD_DIR 同样重定向，避免测试产物污染真实数据目录；
- .env 里 AGENT_MODE=deepagents 且依赖真实 Key，测试统一强制为 demo 模式，
  只验证多轮上下文与记忆注入链路（两条链路在 runner 组装层与模型无关）。
"""

from fastapi.testclient import TestClient
import pytest

from app import database
from app.config import settings


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    # 业务库指到临时文件；init_db 幂等，兼容空库与重复建表。
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.sqlite3")
    database.init_db()

    # runner 与 routes 各自以 from-import 持有目录常量，两个模块都要重定向。
    import app.agent.runner as runner_mod
    import app.api.routes as routes_mod
    outputs = tmp_path / "outputs"
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(runner_mod, "OUTPUT_DIR", outputs)
    monkeypatch.setattr(routes_mod, "OUTPUT_DIR", outputs)
    monkeypatch.setattr(routes_mod, "UPLOAD_DIR", uploads)

    # 强制 demo 模式：不调用大模型，聚焦上下文/记忆链路验证。
    monkeypatch.setattr(settings, "agent_mode", "demo")
    yield tmp_path


@pytest.fixture(autouse=True)
def isolated_logs(tmp_path_factory):
    """日志重定向到临时目录：测试不写真实 data/logs，且每个测试独立可断言。"""
    from app.logging_config import configure_logging
    log_dir = tmp_path_factory.mktemp("logs")
    configure_logging(log_dir, level="DEBUG", force=True)
    yield log_dir


@pytest.fixture
def client():
    # TestClient 不进入 with 生命周期（lifespan 的 init_db 已由 fixture 显式完成）。
    from app.main import app
    return TestClient(app)
