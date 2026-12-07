"""P2 能力测试：PDF 页码标记、事件结构化载荷、消息历史派生、会话聚合成果。

设计取舍：消息历史不新增 messages 表，而是从 tasks 派生，避免双写不一致；
因此测试重点验证派生顺序与"未完成轮次不伪造 assistant 消息"。
"""

import pytest

from app.services.task_service import (create_task, update_task, add_event, get_events,
                                       register_artifact)
from app.services.conversation_service import create_conversation


def test_pdf_pages_are_marked(isolated_env, tmp_path):
    """PDF 每页带 [第 N 页] 标记；扫描件无文本时明确标注而非静默空串。"""
    from pypdf import PdfWriter
    from app.services.file_service import extract_text

    path = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_blank_page(width=612, height=792)
    with open(path, "wb") as fh:
        writer.write(fh)

    text = extract_text(path)
    assert "[第 1 页]" in text and "[第 2 页]" in text
    assert "无可提取文本" in text


def test_event_payload_roundtrip(isolated_env):
    """事件 payload 以 JSON 落库并在读取时还原为字典；无 payload 时为空对象。"""
    task = create_task("载荷测试", "demo")
    add_event(task["id"], "artifact", "文件已生成", {"filename": "报告.docx", "kind": "docx"})
    add_event(task["id"], "started", "开始执行")

    events = get_events(task["id"])
    artifact = next(e for e in events if e["event_type"] == "artifact")
    assert artifact["payload"] == {"filename": "报告.docx", "kind": "docx"}
    started = next(e for e in events if e["event_type"] == "started")
    assert started["payload"] == {}


def test_message_history_derived_from_tasks(isolated_env, client):
    """消息历史按轮次派生：user 一定有，assistant 仅在已完成且有结果时出现。"""
    cid = client.post("/api/conversations").json()["id"]
    # 第一轮：已完成的任务轮
    done = create_task("生成周报", "demo", cid)
    update_task(done["id"], status="completed", result_text="周报已生成")
    # 第二轮：仍在执行的聊天轮（不应出现 assistant 消息）
    pending = create_task("你好", "demo", cid, kind="chat")
    update_task(pending["id"], status="running", result_text="")

    messages = client.get(f"/api/conversations/{cid}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"] == "生成周报"
    assert messages[1]["content"] == "周报已生成"
    assert messages[2]["kind"] == "chat" and messages[2]["content"] == "你好"
    assert client.get("/api/conversations/not-exist/messages").status_code == 404


def test_conversation_files_aggregate_registered_only(isolated_env, client):
    """会话成果汇总该会话全部轮次，且只返回登记过的成果（过滤临时文件）。"""
    from app.api import routes as routes_mod
    cid = client.post("/api/conversations").json()["id"]
    first = create_task("第一轮", "demo", cid)
    folder = routes_mod.OUTPUT_DIR / first["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "成果一.docx").write_bytes(b"x" * 200)
    (folder / "tmp.tmp").write_bytes(b"x" * 200)
    register_artifact(first["id"], "成果一.docx", "docx")

    items = client.get(f"/api/conversations/{cid}/files").json()
    assert [i["filename"] for i in items] == ["成果一.docx"]
    assert items[0]["task_id"] == first["id"] and items[0]["size"] == 200
    assert client.get("/api/conversations/not-exist/files").status_code == 404


def test_tool_artifact_event_carries_payload(isolated_env, monkeypatch):
    """工具生成成果时写入结构化 payload，前端可直接拿到文件名与类型。"""
    import app.agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "OUTPUT_DIR", isolated_env / "outputs")
    monkeypatch.setattr(tools_mod, "UPLOAD_DIR", isolated_env / "uploads")
    task = create_task("生成 md", "demo")
    tools = {t.name: t for t in tools_mod.build_tools(task["id"])}
    tools["create_markdown_document"].invoke({"filename": "说明.md", "content": "# 标题\n\n正文"})

    artifact = next(e for e in get_events(task["id"]) if e["event_type"] == "artifact")
    assert artifact["payload"]["filename"] == "说明.md"
    assert artifact["payload"]["kind"] == "md"
