"""长期记忆测试：持久化保存/读取准确性、跨会话自动调用、手动 CRUD。"""

from docx import Document

from app import database
from app.services import memory_service
from app.services.task_service import get_events, get_task


def test_memory_crud_and_dedup(isolated_env, client):
    saved = client.post("/api/memories", data={"content": "报告统一使用公司品牌模板", "kind": "preference"})
    assert saved.status_code == 200
    item = saved.json()
    assert item["kind"] == "preference"
    assert item["content"] == "报告统一使用公司品牌模板"

    # 完全相同的内容去重，返回 409。
    again = client.post("/api/memories", data={"content": "报告统一使用公司品牌模板", "kind": "preference"})
    assert again.status_code == 409

    # 列表读取准确；kind 筛选只返回对应类型。
    assert any(m["content"] == "报告统一使用公司品牌模板" for m in client.get("/api/memories").json())
    only_pref = client.get("/api/memories", params={"kind": "preference"}).json()
    assert all(m["kind"] == "preference" for m in only_pref)

    # 删除幂等：删除成功 → 再删 404。
    assert client.delete(f"/api/memories/{item['id']}").status_code == 200
    assert client.delete(f"/api/memories/{item['id']}").status_code == 404
    assert client.get("/api/memories").json() == []


def test_memory_validations(isolated_env, client):
    # 空 content 在 FastAPI 表单层就被判为缺失（422）；
    # 纯空白字符能通过表单层，但被业务校验拦截为 400。
    assert client.post("/api/memories", data={"content": "", "kind": "fact"}).status_code == 422
    assert client.post("/api/memories", data={"content": "   ", "kind": "fact"}).status_code == 400
    assert client.post("/api/memories", data={"content": "内容", "kind": "别的"}).status_code == 400
    assert client.get("/api/memories", params={"kind": "别的"}).json() == []


def test_memory_persists_across_restart(isolated_env):
    # 模拟服务重启：重新执行 init_db（幂等建表 + 迁移）后记忆仍在。
    memory_service.save_memory("用户偏好简体中文输出", kind="preference")
    database.init_db()
    contents = [m["content"] for m in memory_service.list_memories()]
    assert "用户偏好简体中文输出" in contents


def test_interaction_auto_saved_after_task(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    response = client.post(f"/api/conversations/{cid}/tasks", data={"prompt": "整理本月考勤数据"})
    task_id = response.json()["id"]
    task = get_task(task_id)
    assert task["status"] == "completed"

    # 任务完成后自动沉淀 interaction 记忆，且事件流水可见 memory_saved。
    memories = memory_service.list_memories(kind="interaction")
    assert any("整理本月考勤数据" in m["content"] for m in memories)
    types = [event["event_type"] for event in get_events(task_id)]
    assert "memory_saved" in types


def test_memory_recalled_in_new_conversation(isolated_env, client):
    # 跨会话自动调用：会话 A 产生的记忆，在全新的会话 B 中被自动注入。
    cid_a = client.post("/api/conversations").json()["id"]
    client.post(f"/api/conversations/{cid_a}/tasks", data={"prompt": "给华东区写销售分析"})
    assert any("给华东区写销售分析" in m["content"] for m in memory_service.list_memories())

    cid_b = client.post("/api/conversations").json()["id"]
    response = client.post(f"/api/conversations/{cid_b}/tasks", data={"prompt": "再处理一个新任务"})
    task_b = get_task(response.json()["id"])
    assert task_b["status"] == "completed"

    # 会话 B 的任务成果中包含会话 A 沉淀的记忆内容 → 新会话自动调用记忆生效。
    doc = Document(isolated_env / "outputs" / task_b["id"] / "demo_office_report.docx")
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "长期记忆" in text
    assert "给华东区写销售分析" in text
    types = [event["event_type"] for event in get_events(task_b["id"])]
    assert "memory_loaded" in types


def test_manual_preference_recalled_in_new_conversation(isolated_env, client):
    # 手动录入的偏好设置同样在新任务中自动调用。
    client.post("/api/memories", data={"content": "所有金额单位统一为万元", "kind": "preference"})
    response = client.post("/api/tasks", data={"prompt": "生成销售汇总表"})
    task = get_task(response.json()["id"])
    assert task["status"] == "completed"
    doc = Document(isolated_env / "outputs" / task["id"] / "demo_office_report.docx")
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "所有金额单位统一为万元" in text
