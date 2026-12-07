"""Markdown 输出链路测试：工具落盘、内容完整性、验收兜底。

覆盖问题场景：模型口头声称"已生成 md"但实际 0 个成果文件。
"""

from pathlib import Path
import json


def test_make_markdown_writes_utf8_file(isolated_env):
    """office_service.make_markdown 落盘：UTF-8 编码、保留 Markdown 原始语法。"""
    from app.services.office_service import make_markdown
    target = isolated_env / "outputs" / "t1" / "复盘.md"
    content = "# 销售复盘\n\n## 结论\n- 收入增长 **12.8%**\n\n| 指标 | 值 |\n| --- | --- |\n| 收入 | 30 万 |\n"
    make_markdown(target, content)
    assert target.is_file()
    # 内容逐字节一致（无 BOM、换行未被改写），中文与表格语法完整可读。
    assert target.read_text(encoding="utf-8") == content


def test_create_markdown_tool_registered_and_writes(isolated_env, monkeypatch):
    """create_markdown_document 工具存在，调用后真实产出 .md 且写 artifact 事件。"""
    import app.agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "OUTPUT_DIR", isolated_env / "outputs")
    monkeypatch.setattr(tools_mod, "UPLOAD_DIR", isolated_env / "uploads")
    from app.services.task_service import create_task, get_events
    task = create_task("生成 md 报告", "demo")

    tools = {t.name: t for t in tools_mod.build_tools(task["id"])}
    assert "create_markdown_document" in tools

    # 缺省扩展名自动补 .md；带路径的文件名被裁剪为纯文件名。
    out = tools["create_markdown_document"].invoke(
        {"filename": "../../报告_总结", "content": "# 报告\n\n正文内容"})
    assert "已生成 Markdown" in out

    folder = isolated_env / "outputs" / task["id"]
    files = sorted(p.name for p in folder.iterdir())
    assert files == ["报告_总结.md"]
    assert (folder / "报告_总结.md").read_text(encoding="utf-8").startswith("# 报告")
    # artifact 事件可被前端实时看到。
    assert any("Markdown 文件已生成" in e["message"] for e in get_events(task["id"]))


def test_empty_markdown_content_rejected(isolated_env, monkeypatch):
    """空内容不产生空壳文件，工具返回明确提示。"""
    import app.agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "OUTPUT_DIR", isolated_env / "outputs")
    monkeypatch.setattr(tools_mod, "UPLOAD_DIR", isolated_env / "uploads")
    from app.services.task_service import create_task
    task = create_task("生成 md", "demo")
    tools = {t.name: t for t in tools_mod.build_tools(task["id"])}
    out = tools["create_markdown_document"].invoke({"filename": "x.md", "content": "   "})
    assert "不能为空" in out
    folder = isolated_env / "outputs" / task["id"]
    assert not list(folder.iterdir())


def test_runner_fallback_saves_markdown(isolated_env, monkeypatch):
    """验收兜底：deepagents 模式零成果文件、最终回复是 Markdown 正文时自动落盘 .md。"""
    import app.agent.runner as runner_mod
    from app.config import settings
    from app.services.task_service import create_task, get_task, get_events

    task = create_task("帮我生成md格式的总结报告", "demo")
    long_md = "# 2026上半年销售复盘\n\n## 关键结论\n- 收入 236 万元\n- 客单价环比下降 4.4%\n" + "补充说明。" * 40

    # 用桩替换真实 Agent：直接返回一段 Markdown 文本，模拟"只贴文本未调工具"。
    monkeypatch.setattr(settings, "agent_mode", "deepagents")
    # 测试环境未安装/不希望连接真实 checkpointer，整体注入假模块：
    # thread_config 返回稳定配置，锁用空实现，避免创建 data/agent_checkpoints.sqlite。
    import sys
    import types
    import threading
    fake_ckpt = types.ModuleType("app.agent.checkpointer")
    fake_ckpt.thread_config = lambda tid: {"configurable": {"thread_id": f"task:{tid}"}}
    fake_ckpt.get_invoke_lock = lambda: threading.Lock()
    monkeypatch.setitem(sys.modules, "app.agent.checkpointer", fake_ckpt)

    fake_factory = types.ModuleType("app.agent.agent_factory")
    message_cls = type("AIMessage", (), {"content": long_md})

    class FakeAgent:
        def __init__(self):
            self.values = {"messages": [message_cls()]}

        def invoke(self, _payload, config=None):
            return {}

        def get_state(self, config):
            # 没有 interrupt：模拟正常执行结束。
            return types.SimpleNamespace(tasks=(), values=self.values)

    fake_factory.create_office_agent = lambda _tid: FakeAgent()
    monkeypatch.setitem(sys.modules, "app.agent.agent_factory", fake_factory)

    runner_mod.run_task(task["id"], "帮我生成md格式的总结报告")

    saved = get_task(task["id"])
    assert saved["status"] == "completed"
    folder = runner_mod.OUTPUT_DIR / task["id"]
    md_files = [p for p in folder.iterdir() if p.suffix == ".md"]
    assert md_files, "兜底未落盘 Markdown 文件"
    assert "销售复盘" in md_files[0].read_text(encoding="utf-8")
    assert any("自动保存 Markdown" in e["message"] for e in get_events(task["id"]))
    # 验收统计到真实文件，不再报 0 个成果。
    assert any("发现 1 个非空成果文件" in e["message"] for e in get_events(task["id"]))
