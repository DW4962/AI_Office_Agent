"""原有功能回归：新增会话/记忆模块不能影响既有任务链路。"""

from app.services.task_service import get_task


def test_standalone_task_still_works(isolated_env, client):
    # 原独立任务接口保持原行为：不关联任何会话，正常排队并完成。
    response = client.post("/api/tasks", data={"prompt": "独立生成一份周报"})
    assert response.status_code == 200
    task = response.json()
    assert task["conversation_id"] is None
    task = get_task(task["id"])
    assert task["status"] == "completed"


def test_existing_read_endpoints(isolated_env, client):
    # 列表 / 详情 / 统计 / 健康检查接口全部可用。
    client.post("/api/tasks", data={"prompt": "生成一份月度报告"})
    assert client.get("/api/tasks").status_code == 200
    assert client.get("/api/stats").status_code == 200
    assert client.get("/api/files").status_code == 200
    assert client.get("/health").json()["status"] == "ok"

    tasks = client.get("/api/tasks").json()
    detail = client.get(f"/api/tasks/{tasks[0]['id']}")
    assert detail.status_code == 200
    assert "files" in detail.json()
    assert client.get("/api/tasks/不存在").status_code == 404


def test_legacy_database_migration(isolated_env, monkeypatch):
    # 旧版本数据库（tasks 无 conversation_id 列）执行 init_db 后向前兼容：
    # 旧任务保留、可继续查询，新列可写。
    from app import database
    from app.services.task_service import create_task, get_task, list_tasks
    import sqlite3

    # 直接构造 2.0 结构的旧库：只有 tasks 三列核心结构，没有 conversation_id。
    legacy = isolated_env / "legacy.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.execute("""CREATE TABLE tasks(
        id TEXT PRIMARY KEY, prompt TEXT NOT NULL, status TEXT NOT NULL,
        mode TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        result_text TEXT DEFAULT '', error_text TEXT DEFAULT '')""")
    conn.execute("INSERT INTO tasks(id,prompt,status,mode,created_at,updated_at) "
                 "VALUES('legacy-1','旧任务','completed','demo','2026-01-01','2026-01-01')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", legacy)
    database.init_db()
    legacy_task = get_task("legacy-1")
    assert legacy_task is not None and legacy_task["prompt"] == "旧任务"
    assert legacy_task["conversation_id"] is None
    # 迁移后新任务可以写入会话归属。
    new_task = create_task("新任务", "demo", "conv-x")
    assert get_task(new_task["id"])["conversation_id"] == "conv-x"
    assert len(list_tasks()) == 2
