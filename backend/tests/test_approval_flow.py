"""P1 人工审批闭环测试：记录生命周期、接口校验、幂等与删除保护。

真实 interrupt 需要大模型执行，测试聚焦确定性部分：
- approvals 表读写与"只能处理一次"的条件更新；
- 接口 404/409 边界；
- 等待审批的任务/会话不允删除。
"""

from app.services.approval_service import (create_approval, get_approval, list_pending_approvals,
                                           has_pending, resolve_approval)
from app.services.task_service import create_task, update_task, get_task
from app.services.conversation_service import create_conversation, count_active_turns


def _waiting_task(conversation_id: str = ""):
    """构造一条处于 waiting_approval 的任务，并写入 pending 审批。"""
    task = create_task("生成季度报告", "demo", conversation_id)
    update_task(task["id"], status="waiting_approval")
    approval_id = create_approval(task["id"], conversation_id,
                                  {"interrupts": [{"action_requests": [{"name": "create_word_document"}]}],
                                   "thread_id": f"task:{task['id']}"})
    return task["id"], approval_id


def test_approval_lifecycle_and_single_resolution(isolated_env):
    tid, aid = _waiting_task()
    assert has_pending(tid)
    item = get_approval(aid)
    assert item["status"] == "pending"
    assert item["payload"]["thread_id"] == f"task:{tid}"
    assert [a["id"] for a in list_pending_approvals(tid)] == [aid]

    # 第一次处理成功；第二次条件更新失败，保证工具不会被重复执行。
    assert resolve_approval(aid, "approve", "同意生成") is True
    assert resolve_approval(aid, "reject", "重复提交") is False
    resolved = get_approval(aid)
    assert resolved["status"] == "resolved" and resolved["decision"] == "approve"
    assert not has_pending(tid)
    assert list_pending_approvals(tid) == []


def test_resolve_approval_rejects_invalid_decision(isolated_env):
    tid, aid = _waiting_task()
    try:
        resolve_approval(aid, "maybe")
    except ValueError as exc:
        assert "approve" in str(exc)
    else:
        raise AssertionError("非法 decision 未被拒绝")


def test_pending_approvals_api_requires_existing_task(isolated_env, client):
    assert client.get("/api/tasks/not-exist/approvals").status_code == 404
    tid, _ = _waiting_task()
    items = client.get(f"/api/tasks/{tid}/approvals").json()
    assert len(items) == 1 and items[0]["status"] == "pending"


def test_decide_approval_api_guards(isolated_env, client, monkeypatch):
    """接口层：审批不存在 404、已处理 409、任务不在等待审批 409、正常提交 200。"""
    import app.api.routes as routes_mod
    calls = {}
    # 恢复执行需要真实模型，测试里替换为"记录调用 + 消费审批"，专注契约校验。
    def fake_resume(aid, decision, reason):
        calls.update(aid=aid, decision=decision)
        from app.services.approval_service import resolve_approval
        resolve_approval(aid, decision, reason)
    monkeypatch.setattr(routes_mod, "resume_approved_task", fake_resume)

    tid, aid = _waiting_task()
    # 审批不属于该任务 → 404。
    other = create_task("另一个任务", "demo")
    assert client.post(f"/api/tasks/{other['id']}/approvals/{aid}",
                       json={"decision": "approve"}).status_code == 404

    # 非法 decision → 422（Pydantic 枚举校验）。
    assert client.post(f"/api/tasks/{tid}/approvals/{aid}",
                       json={"decision": "maybe"}).status_code == 422

    ok = client.post(f"/api/tasks/{tid}/approvals/{aid}",
                     json={"decision": "approve", "reason": "同意"})
    assert ok.status_code == 200
    assert ok.json()["status"] == "resuming"
    assert calls == {"aid": aid, "decision": "approve"}
    assert get_approval(aid)["status"] == "resolved"

    # 重复提交 → 409。
    again = client.post(f"/api/tasks/{tid}/approvals/{aid}", json={"decision": "approve"})
    assert again.status_code == 409


def test_decide_approval_requires_waiting_status(isolated_env, client):
    """审批存在但任务已不在 waiting_approval（例如被外部改成 completed）→ 409。"""
    tid, aid = _waiting_task()
    update_task(tid, status="completed")
    resp = client.post(f"/api/tasks/{tid}/approvals/{aid}", json={"decision": "approve"})
    assert resp.status_code == 409
    assert get_approval(aid)["status"] == "pending"  # 未被误消费


def test_waiting_task_blocks_deletion(isolated_env, client):
    """等待审批属于活跃状态：任务与会话都不允许删除，避免孤儿 checkpoint/审批。"""
    cid = create_conversation()["id"]
    tid, _ = _waiting_task(cid)
    assert count_active_turns(cid) == 1
    assert client.delete(f"/api/tasks/{tid}").status_code == 409
    assert client.delete(f"/api/conversations/{cid}").status_code == 409


def test_approval_rows_cascade_on_task_delete(isolated_env):
    """任务删除后审批记录同步清理，不留孤儿。"""
    from app.services.task_service import delete_task_data
    tid, aid = _waiting_task()
    # 先把任务置回可删除状态，直接验证数据层级联。
    update_task(tid, status="completed")
    counts = delete_task_data(tid)
    assert counts["approvals"] == 1
    assert get_approval(aid) is None
