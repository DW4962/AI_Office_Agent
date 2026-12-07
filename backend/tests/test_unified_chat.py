"""统一对话入口测试：意图路由、聊天轮落库、上下文跨轮次承接、统计隔离。"""

from docx import Document

from app.services import chat_service
from app.services.conversation_service import build_context_block
from app.services.task_service import get_task, stats_summary


def test_intent_heuristic_demo_mode(isolated_env):
    # demo 模式无大模型 → 启发式：明确闲聊信号判 chat，任务词判 task。
    assert chat_service.classify_intent("你好呀") == "chat"
    assert chat_service.classify_intent("谢谢啦，再见") == "chat"
    assert chat_service.classify_intent("帮我写一份周报") == "task"
    assert chat_service.classify_intent("生成季度分析报告") == "task"
    # 无任务词的普通聊天判 chat。
    assert chat_service.classify_intent("今天有点累，随便聊聊") == "chat"


def test_chat_turn_is_stored_in_conversation(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    response = client.post(f"/api/conversations/{cid}/chat", data={"content": "你好呀，在吗"})
    assert response.status_code == 200
    data = response.json()
    # demo 模式返回兜底回复，但轮次必须完整落库并立即完成。
    assert data["kind"] == "chat"
    assert "演示模式" in data["reply"]
    assert data["turn"]["kind"] == "chat"
    assert data["turn"]["status"] == "completed"
    # 会话详情包含该聊天轮；首条消息自动命名会话。
    detail = client.get(f"/api/conversations/{cid}").json()
    assert detail["title"] == "你好呀，在吗"
    assert len(detail["tasks"]) == 1
    assert detail["tasks"][0]["kind"] == "chat"


def test_task_and_chat_share_one_conversation_chain(isolated_env, client):
    """核心场景：聊天与任务在同一会话链路里连贯承接。"""
    cid = client.post("/api/conversations").json()["id"]
    # 第 1 轮：闲聊。
    client.post(f"/api/conversations/{cid}/chat", data={"content": "你好呀，第一次来"})
    # 第 2 轮：工作任务。
    task_response = client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份销售报告"})
    assert task_response.json()["kind"] == "task"
    task_id = task_response.json()["task"]["id"]
    assert get_task(task_id)["status"] == "completed"
    # 第 3 轮：再闲聊——回复链路里应能引用到前面的任务与聊天（上下文块包含两种轮次）。
    chat_response = client.post(f"/api/conversations/{cid}/chat", data={"content": "辛苦啦"})
    assert chat_response.json()["kind"] == "chat"

    block = build_context_block(cid)
    assert "你好呀，第一次来" in block        # 聊天轮进入上下文
    assert "生成一份销售报告" in block        # 任务轮进入上下文
    assert len(client.get(f"/api/conversations/{cid}").json()["tasks"]) == 3

    # 端到端：第 2 轮任务 DOCX 的上下文块中嵌入了第 1 轮聊天内容 → 模型可承接闲聊再干活。
    doc = Document(isolated_env / "outputs" / task_id / "demo_office_report.docx")
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "你好呀，第一次来" in text


def test_attachment_forces_task_intent(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    response = client.post(f"/api/conversations/{cid}/chat",
                           data={"content": "看看这个"},
                           files={"files": ("notes.txt", b"hello data", "text/plain")})
    assert response.status_code == 200
    data = response.json()
    # 带附件的输入即使像聊天，也必须路由为任务。
    assert data["kind"] == "task"
    assert get_task(data["task"]["id"])["status"] == "completed"


def test_stats_exclude_chat_turns(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    client.post(f"/api/conversations/{cid}/chat", data={"content": "你好呀"})
    client.post(f"/api/conversations/{cid}/chat", data={"content": "再聊两句"})
    client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份周报"})
    stats = stats_summary()
    # 2 条聊天轮不计入任务统计：任务总数=1、完成率 100%。
    assert stats["totals"]["tasks"] == 1
    assert stats["totals"]["completed"] == 1


def test_unified_chat_validations(isolated_env, client):
    assert client.post("/api/conversations/不存在/chat", data={"content": "hi"}).status_code == 404
    cid = client.post("/api/conversations").json()["id"]
    assert client.post(f"/api/conversations/{cid}/chat", data={"content": ""}).status_code == 422
    # 单字输入（如"写"）在启发式下判为聊天（任务关键词均≥2字），正常返回回复而非报错。
    single = client.post(f"/api/conversations/{cid}/chat", data={"content": "嗯"})
    assert single.status_code == 200
    assert single.json()["kind"] == "chat"


def test_standalone_task_regression(isolated_env, client):
    # 原独立任务接口不受统一入口影响。
    response = client.post("/api/tasks", data={"prompt": "独立生成一份周报"})
    assert response.status_code == 200
    assert response.json()["kind"] == "task"


# ===== 对话式工作台命令 =====

def test_intent_classifier_routes_commands(isolated_env):
    # 命令关键词优先级高于任务/聊天启发式，三分类边界清晰。
    assert chat_service.classify_intent("新建会话") == "command"
    assert chat_service.classify_intent("删除当前会话") == "command"
    assert chat_service.classify_intent("打开可视化大屏") == "command"
    assert chat_service.classify_intent("现在有多少任务") == "command"
    # 相似但不构成命令的表达仍走原意图。
    assert chat_service.classify_intent("帮我写一份周报") == "task"
    assert chat_service.classify_intent("你好呀") == "chat"


def test_query_commands_answer_inline(isolated_env, client):
    # 数据查询类命令：后端执行查询，摘要作为聊天轮回复返回并落库。
    cid = client.post("/api/conversations").json()["id"]
    client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份销售报告"})
    response = client.post(f"/api/conversations/{cid}/chat", data={"content": "现在有多少任务"})
    assert response.status_code == 200
    data = response.json()
    assert data["kind"] == "action" and data["action"] is None
    assert "共 1 个任务" in data["reply"]
    assert "完成率 100.0%" in data["reply"]
    # 命令轮以 chat 轮落库，会话链路连续。
    detail = client.get(f"/api/conversations/{cid}").json()
    assert len(detail["tasks"]) == 2
    assert detail["tasks"][1]["kind"] == "chat"

    # 记忆查询：任务完成后自动沉淀的记忆出现在摘要里。
    client.post(f"/api/conversations/{cid}/chat", data={"content": "有哪些记忆"})
    data = client.post(f"/api/conversations/{cid}/chat", data={"content": "看看我的记忆"}).json()
    assert "生成一份销售报告" in data["reply"]


def test_action_commands_return_frontend_actions(isolated_env, client):
    # 界面动作类命令：后端不直接执行，返回 action 交给前端（带用户确认流程）。
    cid = client.post("/api/conversations").json()["id"]
    nav = client.post(f"/api/conversations/{cid}/chat", data={"content": "打开可视化大屏"}).json()
    assert nav["kind"] == "action" and nav["action"] == "navigate" and nav["view"] == "dashboard"
    new_conv = client.post(f"/api/conversations/{cid}/chat", data={"content": "新建会话"}).json()
    assert new_conv["action"] == "new_conversation"
    # 后端没有真的创建新会话：仍只有 1 个会话（由前端执行动作）。
    assert len(client.get("/api/conversations").json()) == 1
    dele = client.post(f"/api/conversations/{cid}/chat", data={"content": "删除当前会话"}).json()
    assert dele["action"] == "delete_conversation"
    assert "确认后才会执行" in dele["reply"]
    # 后端没有真的删除：会话仍在（删除由前端确认后发起）。
    assert client.get(f"/api/conversations/{cid}").status_code == 200


def test_command_chain_keeps_context(isolated_env, client):
    # 命令轮进入会话历史：后续任务轮的上下文包含命令问答，链路无断层。
    cid = client.post("/api/conversations").json()["id"]
    client.post(f"/api/conversations/{cid}/chat", data={"content": "现在有多少任务"})
    task = client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份月度总结"}).json()
    assert task["kind"] == "task"
    block = build_context_block(cid)
    assert "现在有多少任务" in block


# ===== 会话删除接口（此前缺失的真实根因：DELETE 路由从未在主项目实现） =====

def test_delete_conversation_cascades(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    # 造两轮数据：聊天轮 + 完成任务轮（含事件与文件登记）。
    client.post(f"/api/conversations/{cid}/chat", data={"content": "你好"})
    task_id = client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份周报"}).json()["task"]["id"]
    from app.services.task_service import get_task
    assert get_task(task_id)["status"] == "completed"

    response = client.delete(f"/api/conversations/{cid}")
    assert response.status_code == 200
    deleted = response.json()["deleted"]
    assert deleted["tasks"] == 2
    assert deleted["task_events"] >= 1
    assert deleted["conversations"] == 1
    # 删除后会话与任务均不可查（幂等：再删返回 404）。
    assert client.get(f"/api/conversations/{cid}").status_code == 404
    assert client.delete(f"/api/conversations/{cid}").status_code == 404


def test_delete_blocked_by_active_task(isolated_env, client):
    cid = client.post("/api/conversations").json()["id"]
    # 手动构造一个 running 任务模拟执行中会话。
    from app.services.task_service import create_task, update_task
    task = create_task("执行中的任务", "demo", cid)
    update_task(task["id"], status="running")
    response = client.delete(f"/api/conversations/{cid}")
    assert response.status_code == 409
    # 409 后会话必须仍然存在，不能被部分删除。
    assert client.get(f"/api/conversations/{cid}").status_code == 200


def test_delete_task_cascades(isolated_env, client):
    """单条任务删除：级联清理事件/文件登记，会话与其他轮次不受影响，幂等可重复。"""
    cid = client.post("/api/conversations").json()["id"]
    client.post(f"/api/conversations/{cid}/chat", data={"content": "你好"})
    task_id = client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份周报"}).json()["task"]["id"]

    response = client.delete(f"/api/tasks/{task_id}")
    assert response.status_code == 200
    deleted = response.json()["deleted"]
    assert deleted["tasks"] == 1
    assert deleted["task_events"] >= 1
    # 删除后任务不可查（幂等：再删返回 404），会话仍存在且只剩聊天轮。
    assert client.get(f"/api/tasks/{task_id}").status_code == 404
    assert client.delete(f"/api/tasks/{task_id}").status_code == 404
    detail = client.get(f"/api/conversations/{cid}").json()
    assert len(detail["tasks"]) == 1
    assert detail["tasks"][0]["kind"] == "chat"


def test_delete_task_blocked_when_running(isolated_env, client):
    """排队/执行中的任务返回 409，完成后可正常删除。"""
    from app.services.task_service import create_task, update_task
    task = create_task("执行中的任务", "demo")
    update_task(task["id"], status="running")
    assert client.delete(f"/api/tasks/{task['id']}").status_code == 409
    assert client.get(f"/api/tasks/{task['id']}").status_code == 200
    update_task(task["id"], status="completed")
    assert client.delete(f"/api/tasks/{task['id']}").status_code == 200


def test_task_turn_generates_checklist(isolated_env, client):
    """任意任务轮输入都生成结构化可执行任务清单并落库（plan 字段）。"""
    import json as _json
    cid = client.post("/api/conversations").json()["id"]
    r = client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份周报"}).json()
    assert r["kind"] == "task"
    plan = _json.loads(r["task"]["plan"])
    assert len(plan) >= 3
    assert all("title" in p and "detail" in p for p in plan)


def test_chat_turn_generates_checklist(isolated_env, client):
    """任意聊天轮输入同样触发任务清单生成，多轮输入每轮都有对应清单。"""
    import json as _json
    cid = client.post("/api/conversations").json()["id"]
    r1 = client.post(f"/api/conversations/{cid}/chat", data={"content": "你好"}).json()
    r2 = client.post(f"/api/conversations/{cid}/chat", data={"content": "最近工作有点忙"}).json()
    assert r1["kind"] == "chat" and r2["kind"] == "chat"
    plan1 = _json.loads(r1["turn"]["plan"])
    plan2 = _json.loads(r2["turn"]["plan"])
    assert len(plan1) >= 3 and len(plan2) >= 3
    assert client.get(f"/api/conversations/{cid}").json()["tasks"][0]["plan"]


def test_deepagents_missing_degrades_to_demo(isolated_env, client, monkeypatch):
    """deepagents 依赖缺失时任务不再崩溃：优雅降级为演示执行并写警告事件。"""
    import sys
    from app.config import settings
    # 在 sys.modules 中放置 None：任何对 deepagents 的导入都会抛 ImportError，
    # 从而在已安装/未安装该包的环境中都能确定性地复现"依赖缺失"。
    monkeypatch.setitem(sys.modules, "deepagents", None)
    monkeypatch.setattr(settings, "agent_mode", "deepagents")
    cid = client.post("/api/conversations").json()["id"]
    r = client.post(f"/api/conversations/{cid}/chat", data={"content": "生成一份周报"}).json()
    task_id = r["task"]["id"]
    from app.services.task_service import get_task, get_events
    task = get_task(task_id)
    # 任务正常完成（降级为演示执行），而非 failed + ModuleNotFoundError。
    assert task["status"] == "completed"
    assert "Demo 任务完成" in (task["result_text"] or "")
    assert any("降级" in e["message"] for e in get_events(task_id))
