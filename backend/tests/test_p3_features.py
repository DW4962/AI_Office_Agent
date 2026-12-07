"""P3 能力测试：会话归档/恢复、健康检查字段、归档不破坏数据。"""

from app.services.task_service import create_task, update_task


def test_archive_hides_and_restores_conversation(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    assert [c["id"] for c in client.get("/api/conversations").json()] == [cid]

    resp = client.post(f"/api/conversations/{cid}/archive")
    assert resp.status_code == 200 and resp.json()["status"] == "archived"
    assert client.get("/api/conversations").json() == []
    archived = client.get("/api/conversations", params={"status": "archived"}).json()
    assert [c["id"] for c in archived] == [cid]

    # 重复归档幂等，不报错也不产生额外记录。
    assert client.post(f"/api/conversations/{cid}/archive").status_code == 200

    restored = client.post(f"/api/conversations/{cid}/archive", params={"archived": False})
    assert restored.status_code == 200 and restored.json()["status"] == "active"
    assert [c["id"] for c in client.get("/api/conversations").json()] == [cid]


def test_archive_keeps_messages_and_files(isolated_env, client):
    """归档只改状态：消息历史与成果仍可读取，恢复后完整可用。"""
    from app.api import routes as routes_mod
    from app.services.task_service import register_artifact
    cid = client.post("/api/conversations").json()["id"]
    task = create_task("生成周报", "demo", cid)
    update_task(task["id"], status="completed", result_text="周报已完成")
    folder = routes_mod.OUTPUT_DIR / task["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "周报.docx").write_bytes(b"x" * 200)
    register_artifact(task["id"], "周报.docx", "docx")

    client.post(f"/api/conversations/{cid}/archive")
    assert len(client.get(f"/api/conversations/{cid}/messages").json()) == 2
    assert [f["filename"] for f in client.get(f"/api/conversations/{cid}/files").json()] == ["周报.docx"]


def test_archive_guards(isolated_env, client):
    assert client.post("/api/conversations/not-exist/archive").status_code == 404
    assert client.get("/api/conversations", params={"status": "bad"}).status_code == 400


def test_health_reports_capabilities(isolated_env, client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["mode"]
    assert body["version"] and body["uptime_seconds"] >= 0
    assert body["continuous_conversation"] is True and body["hitl_approval"] is True
