"""多轮对话测试：会话内任务关联、前几轮上下文注入、事件可追溯。"""

from docx import Document

from app.services.conversation_service import build_context_block, get_conversation_context
from app.services.task_service import get_events, get_task


def _submit_turn(client, cid, prompt):
    # 在会话内提交一轮任务；响应体在后台任务执行前序列化（状态 queued），
    # 完成态需要再查一次详情。
    response = client.post(f"/api/conversations/{cid}/tasks", data={"prompt": prompt})
    assert response.status_code == 200
    task_id = response.json()["id"]
    return task_id, get_task(task_id)


def test_tasks_are_linked_to_conversation(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    first_id, first = _submit_turn(client, cid, "生成第一季度销售报告")
    assert first["conversation_id"] == cid
    assert first["status"] == "completed"

    detail = client.get(f"/api/conversations/{cid}").json()
    # 会话详情按时间正序携带全部轮次；首轮标题被更新为任务摘要。
    assert len(detail["tasks"]) == 1
    assert detail["title"] == "生成第一季度销售报告"
    assert detail["tasks"][0]["id"] == first_id


def test_second_turn_includes_first_turn_context(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    _submit_turn(client, cid, "生成第一季度销售报告")
    second_id, second = _submit_turn(client, cid, "把上次的结果改成 PPT")
    assert second["status"] == "completed"

    # 上下文组装层：第 2 轮能取到第 1 轮的"需求 + 结果"。
    context = get_conversation_context(cid)
    assert len(context) == 2  # 第 2 轮 completed 后也进入历史（供第 3 轮引用）
    block = build_context_block(cid)
    assert "生成第一季度销售报告" in block
    assert "Demo 任务完成" in block

    # 端到端：第 2 轮生成的 DOCX 正文里嵌入了"第 1 轮"的对话记录，证明注入真实生效。
    outputs = isolated_env / "outputs" / second_id
    doc = Document(outputs / "demo_office_report.docx")
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "第 1 轮" in text
    assert "生成第一季度销售报告" in text

    # 事件流水可追溯：context_loaded 出现在第 2 轮、且写明引用了会话。
    types = [event["event_type"] for event in get_events(second_id)]
    assert "context_loaded" in types
    first_types = [event["event_type"] for event in get_events(context[0]["id"])]
    assert "context_loaded" in first_types  # 第 1 轮也有"这是首轮"的记录


def test_failed_or_pending_turns_are_not_referenced(isolated_env, client):
    # 只有 completed 的轮次才进入上下文；手动构造一个 failed 任务验证过滤。
    from app.services.task_service import create_task, update_task
    cid = client.post("/api/conversations").json()["id"]
    task = create_task("草稿任务", "demo", cid)
    update_task(task["id"], status="failed", error_text="模拟失败")
    assert build_context_block(cid) == ""


def test_conversation_submit_validations(isolated_env, client):
    assert client.post("/api/conversations/不存在/tasks", data={"prompt": "你好"}).status_code == 404
    cid = client.post("/api/conversations").json()["id"]
    assert client.post(f"/api/conversations/{cid}/tasks", data={"prompt": "x"}).status_code == 400
    assert client.get("/api/conversations/不存在").status_code == 404
