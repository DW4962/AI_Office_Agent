"""任务执行器：在后台线程中运行任务，把过程写进事件表，并做"真实产物"验收。

由 api/routes.py 的 submit 接口通过 BackgroundTasks 调用。
"""

import logging

from app.config import settings, OUTPUT_DIR
from app.services.task_service import add_event, update_task, list_files, get_task, register_artifact
from app.services.office_service import make_docx, make_markdown
from app.services.conversation_service import build_context_block, touch_conversation
from app.services.memory_service import build_memory_block, remember_interaction
from app.services.approval_service import (create_approval, get_approval, resolve_approval)

logger = logging.getLogger("office.runner")


def compose_prompt(task_id: str, prompt: str) -> str:
    """组装最终执行提示词：长期记忆 + 会话历史 + 本轮需求。

    - 长期记忆块：跨会话持久化的偏好/关键信息，任何任务（含独立任务）都注入。
    - 会话历史块：任务归属某个 conversation 时注入之前几轮"需求+结果"，
      让每一轮都能正确关联引用上文，实现连续上下文交互。
    - 注入过程写事件流水（context_loaded / memory_loaded），前端 SSE 可见。
    """
    task = get_task(task_id) or {}
    conversation_id = task.get("conversation_id") or ""
    parts: list[str] = []

    memory_block = build_memory_block()
    if memory_block:
        parts.append(memory_block)
        add_event(task_id, "memory_loaded", "已加载长期记忆并注入本轮执行")

    if conversation_id:
        context_block = build_context_block(conversation_id)
        if context_block:
            parts.append(context_block)
            add_event(task_id, "context_loaded",
                      f"已关联会话 {conversation_id[:8]}… 的前几轮对话，本轮将引用上文")
        else:
            add_event(task_id, "context_loaded", "这是本会话的第一轮对话，暂无历史可引用")

    parts.append("## 本轮需求\n" + prompt)
    return "\n\n".join(parts)


def demo_run(task_id: str, prompt: str):
    """无 API Key 的演示模式：生成真实可打开的 DOCX，但不调用 LLM。"""
    add_event(task_id, "plan", "Demo 模式：使用演示模板执行，不调用大模型")
    # 把用户任务描述和上传文件清单写进报告，方便验证整条链路。
    files = list_files(task_id)
    content = f"""# 任务内容

{prompt}

## 上传文件
""" + ("\n".join(f"- {f['filename']}" for f in files) if files else "本次没有上传文件。") + """

## 执行说明
当前是 Demo 模式，用于验证任务提交、状态推送和 Office 文件下载链路。
真实模型模式请设置 AGENT_MODE=deepagents 并配置 DEEPSEEK_API_KEY。
"""
    # 生成真实的 docx 文件到该任务的输出目录。
    folder = OUTPUT_DIR / task_id
    folder.mkdir(parents=True, exist_ok=True)
    make_docx(folder / "demo_office_report.docx", "智办公演示报告", content)
    register_artifact(task_id, "demo_office_report.docx", "docx")
    add_event(task_id, "artifact", "已生成 demo_office_report.docx",
              {"filename": "demo_office_report.docx", "kind": "docx"})
    return "Demo 任务完成：已生成 demo_office_report.docx。本次没有调用大模型。"


def collect_agent_result(agent, config) -> str:
    """从最终状态快照里取最后一条非空 AI 文本，作为任务摘要。"""
    snapshot = agent.get_state(config)
    messages = (snapshot.values or {}).get("messages", [])
    for message in reversed(messages):
        if type(message).__name__ != "AIMessage":
            continue
        content = getattr(message, "content", "")
        text = content if isinstance(content, str) else str(content)
        if text.strip():
            return text
    return "Agent 已结束，但没有文本摘要。请检查成果文件和执行事件。"


def pause_for_approval(agent, task_id: str, config) -> bool:
    """检查 Agent 是否在敏感工具前被中断；是则落审批记录并把任务置为 waiting_approval。

    返回 True 表示本轮已暂停等待人工审批，调用方应立即结束本次执行流程，
    不进入成果验收与记忆沉淀（工具尚未真正执行）。
    """
    snapshot = agent.get_state(config)
    interrupts: list[dict] = []
    for task in getattr(snapshot, "tasks", ()) or ():
        for interrupt in getattr(task, "interrupts", ()) or ():
            value = getattr(interrupt, "value", interrupt)
            interrupts.append(value if isinstance(value, dict) else {"value": str(value)})
    if not interrupts:
        return False
    task = get_task(task_id) or {}
    approval_id = create_approval(
        task_id, task.get("conversation_id") or "",
        {"interrupts": interrupts, "thread_id": config["configurable"]["thread_id"]})
    update_task(task_id, status="waiting_approval",
                result_text="等待人工审批：确认后继续生成 Office 成果文件")
    add_event(task_id, "approval_required", f"Agent 请求人工审批，审批编号：{approval_id}",
              {"approval_id": approval_id, "interrupts": len(interrupts)})
    logger.warning("任务等待人工审批 task_id=%s approval_id=%s", task_id, approval_id)
    return True


def finalize_task(task_id: str, prompt: str, result: str):
    """任务收尾：Markdown 兜底、真实产物验收、完成状态、会话活跃时间与记忆沉淀。"""
    # 兜底保障：模型偶尔只在回复里粘贴 Markdown 正文而忘记调用工具。
    # 此时若完全没有成果文件，就把最终文本落盘为 .md，确保用户能拿到可下载文件。
    folder = OUTPUT_DIR / task_id
    has_output = folder.exists() and any(
        p.is_file() and p.stat().st_size > 100 for p in folder.iterdir())
    wants_md = any(k in prompt.lower() for k in ("markdown", ".md", " md "))
    looks_md = any(mark in result for mark in ("\n#", "\n- ", "\n| ", "```"))
    if (settings.agent_mode.lower() == "deepagents" and not has_output
            and len(result) > 200 and (wants_md or looks_md)):
        make_markdown(folder / "智能体输出.md", result)
        register_artifact(task_id, "智能体输出.md", "md")
        add_event(task_id, "artifact", "已根据最终回复自动保存 Markdown 文件：智能体输出.md",
                  {"filename": "智能体输出.md", "kind": "md"})

    # 独立验收：不以模型口头声称为准，检查真实产物。
    # 只统计大小超过 100 字节的文件，过滤掉可能的空壳文件。
    outputs = [p.name for p in folder.iterdir() if p.is_file() and p.stat().st_size > 100] if folder.exists() else []
    add_event(task_id, "validation", f"程序验收：发现 {len(outputs)} 个非空成果文件",
              {"count": len(outputs), "files": outputs})
    if settings.agent_mode.lower() == "deepagents" and not outputs:
        add_event(task_id, "warning", "没有发现成果文件，请检查工具调用是否成功")
    update_task(task_id, status="completed", result_text=result)
    add_event(task_id, "completed", "任务执行流程结束")
    logger.info("任务完成 task_id=%s outputs=%d", task_id, len(outputs))
    # 任务成功后：更新会话活跃时间，并把本轮交互沉淀为长期记忆（跨会话可调用）。
    task = get_task(task_id) or {}
    conversation_id = task.get("conversation_id") or ""
    if conversation_id:
        touch_conversation(conversation_id)
        add_event(task_id, "conversation_updated", f"本轮结果已关联到会话 {conversation_id[:8]}…")
    if remember_interaction(prompt, result, task_id):
        add_event(task_id, "memory_saved", "本轮交互摘要已沉淀为长期记忆，后续会话可自动调用")


def run_task(task_id: str, prompt: str):
    """任务主流程：组装多轮上下文与长期记忆，按模式执行，写回结果并沉淀记忆。"""
    try:
        # 先把任务状态置为 running，清空上一次的错误信息。
        update_task(task_id, status="running", error_text="")
        add_event(task_id, "started", "办公智能体开始处理任务")
        logger.info("任务开始 task_id=%s mode=%s", task_id, settings.agent_mode)
        # 多轮对话 + 长期记忆：把历史上下文注入本轮提示词（两种模式共用）。
        final_prompt = compose_prompt(task_id, prompt)
        if settings.agent_mode.lower() == "demo":
            # 演示模式：不调用大模型。
            result = demo_run(task_id, final_prompt)
        elif settings.agent_mode.lower() == "deepagents":
            add_event(task_id, "planning", "正在初始化 Deep Agents 主 Agent 和专业子 Agent")
            try:
                # 懒加载：只有 deepagents 模式才导入大模型框架，demo 模式无需安装这些依赖。
                from app.agent.agent_factory import create_office_agent
                from app.agent.checkpointer import thread_config, get_invoke_lock
                agent = create_office_agent(task_id)
            except ImportError as exc:
                # 依赖未安装（如 deepagents/langchain 缺失）时优雅降级为演示执行，
                # 任务不再以 ModuleNotFoundError 崩溃，用户仍能拿到可用成果。
                missing = getattr(exc, "name", None) or str(exc)
                add_event(task_id, "warning",
                          f"大模型运行依赖未安装（{missing}），已降级为演示模式执行")
                result = demo_run(task_id, final_prompt)
            else:
                # HITL：带 checkpointer 调用，敏感工具（Word/Excel/PPT）执行前会被中断。
                config = thread_config(task_id)
                with get_invoke_lock():
                    agent.invoke({"messages": [{"role": "user", "content": final_prompt}]}, config=config)
                    # 发现中断：写入审批记录并置为 waiting_approval，本轮到此结束；
                    # 用户在界面明确批准/拒绝后再用 Command(resume=...) 恢复同一线程。
                    if pause_for_approval(agent, task_id, config):
                        return
                result = collect_agent_result(agent, config)
                add_event(task_id, "agent_finished", "Deep Agent 已返回最终消息")
        else:
            raise ValueError("AGENT_MODE 只能是 demo 或 deepagents")

        finalize_task(task_id, prompt, result)
    except Exception as exc:
        # 任何异常都收敛为 failed 状态并写入错误信息，不让后台线程静默失败。
        logger.exception("任务执行失败 task_id=%s", task_id)
        update_task(task_id, status="failed", error_text=f"{type(exc).__name__}: {exc}")
        add_event(task_id, "error", f"任务执行失败：{type(exc).__name__}: {exc}")


def resume_approved_task(approval_id: str, decision: str, reason: str = "") -> bool:
    """人工审批后恢复被中断的执行：把决定送回原 interrupt 节点，而不是重新发起一轮。

    返回 False 表示审批不存在、已处理，或任务不在等待审批状态（调用方据此返回 409）。
    """
    from langgraph.types import Command

    approval = get_approval(approval_id)
    if not approval or approval["status"] != "pending":
        return False
    task_id = approval["task_id"]
    task = get_task(task_id)
    if not task or task["status"] != "waiting_approval":
        return False
    # 条件更新：同一条审批只能被第一个请求处理成功，杜绝重复点击导致工具重复执行。
    if not resolve_approval(approval_id, decision, reason):
        return False
    add_event(task_id, "approval_decision", f"人工审批结果：{decision}；原因：{reason or '未填写'}")
    update_task(task_id, status="running")
    # interrupt 中可能包含多个 action request，每个都必须收到一个决定。
    count = 0
    for item in approval["payload"].get("interrupts", []):
        count += len(item.get("action_requests", [])) or 1
    count = max(count, 1)
    decisions = [({"type": "approve"} if decision == "approve"
                  else {"type": "reject", "message": reason or "用户拒绝该文件生成操作"})
                 for _ in range(count)]
    try:
        from app.agent.agent_factory import create_office_agent
        from app.agent.checkpointer import thread_config, get_invoke_lock
        agent = create_office_agent(task_id)
        config = thread_config(task_id)
        with get_invoke_lock():
            agent.invoke(Command(resume={"decisions": decisions}), config=config)
            # 恢复后可能再次在另一个敏感工具前暂停，需要再走一次审批。
            if pause_for_approval(agent, task_id, config):
                return True
        result = collect_agent_result(agent, config)
        finalize_task(task_id, task["prompt"], result)
    except Exception as exc:
        update_task(task_id, status="failed", error_text=f"{type(exc).__name__}: {exc}")
        add_event(task_id, "error", f"审批恢复执行失败：{type(exc).__name__}: {exc}")
    return True