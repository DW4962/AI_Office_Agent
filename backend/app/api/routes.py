"""HTTP 接口层：任务提交、任务查询、事件流推送、成果文件列表与下载。

所有路由统一挂在 /api 前缀下，前端全部业务请求都走这里。
"""

import asyncio, json, shutil
from collections import Counter
from pathlib import Path
from uuid import uuid4
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel, Field
from typing import Literal
from app.config import settings, UPLOAD_DIR, OUTPUT_DIR
from app.services.task_service import (create_task, create_task_if_idle, get_task, list_tasks,
                                       get_events, add_event, register_file, list_files,
                                       list_artifacts, stats_summary,
                                       list_conversation_tasks, update_task, delete_task_data)
from app.services.file_service import SUPPORTED_EXTENSIONS
from app.services import approval_service, conversation_service, memory_service, chat_service
from app.agent.runner import run_task, resume_approved_task

router = APIRouter(prefix="/api")


class ApprovalDecision(BaseModel):
    """前端审批请求：只能是明确批准或拒绝，不能由模型替用户提交。"""
    decision: Literal["approve", "reject"]
    reason: str = Field(default="", max_length=1000)


@router.get("/tasks")
def tasks():
    # 返回最近的任务列表（service 层已限制 60 条），供前端列表页展示。
    return list_tasks()


@router.get("/stats")
def stats():
    # 可视化大屏数据：任务/事件聚合统计 + 成果文件类型分布。
    data = stats_summary()
    types: Counter = Counter()
    total_size, file_count = 0, 0
    if OUTPUT_DIR.exists():
        for p in OUTPUT_DIR.rglob("*"):
            if p.is_file():
                types[p.suffix.lstrip(".").lower() or "other"] += 1
                total_size += p.stat().st_size
                file_count += 1
    data["files"] = {
        "count": file_count,
        "total_size": total_size,
        "types": [{"name": k, "count": v} for k, v in types.most_common()],
    }
    return data


@router.get("/files")
def all_files():
    # 跨任务的全部成果文件（按任务分组倒序），供"文件与成果"页展示下载入口。
    result = []
    for task in list_tasks():
        folder = OUTPUT_DIR / task["id"]
        if folder.exists():
            for p in sorted(folder.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if p.is_file():
                    result.append({"task_id": task["id"], "prompt": task["prompt"],
                                   "filename": p.name, "size": p.stat().st_size,
                                   "created_at": task["created_at"]})
    return result


async def _save_attachments(task_id: str, files: list[UploadFile]) -> None:
    # 保存任务附件的共用逻辑：白名单校验、大小限制、随机前缀防重名、登记数据库。
    folder = UPLOAD_DIR / task_id
    folder.mkdir(parents=True, exist_ok=True)
    total = 0
    for upload in files:
        if not upload.filename:
            continue
        # 只取文件名部分，防止客户端传入 ../ 之类的路径穿越。
        name = Path(upload.filename).name
        suffix = Path(name).suffix.lower()
        # 扩展名白名单校验（与解析层共用同一常量），不支持的类型跳过并记录一条警告事件。
        if suffix not in SUPPORTED_EXTENSIONS:
            add_event(task_id, "warning", f"不支持的文件类型，已跳过：{name}")
            continue
        data = await upload.read()
        total += len(data)
        # 所有文件累计大小超过上限时直接拒绝（413 Payload Too Large）。
        if total > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"文件总大小超过 {settings.max_upload_mb} MB")
        # 磁盘文件名加 8 位随机前缀，避免同名文件互相覆盖。
        stored = f"{uuid4().hex[:8]}_{name}"
        (folder / stored).write_bytes(data)
        # 数据库记录原始文件名、文件类型和磁盘存储名。
        register_file(task_id, name, suffix.lstrip("."), stored)
        add_event(task_id, "upload", f"已接收文件：{name}")


async def _handle_submit(background_tasks: BackgroundTasks, prompt: str,
                         files: list[UploadFile], conversation_id: str = "",
                         exclusive: bool = False):
    # 提交任务的共用逻辑：校验、建任务、保存附件、投递后台执行。
    # conversation_id 为空 = 独立任务（原 /api/tasks 流程）；非空 = 归属某个会话的一轮。
    # exclusive=True：会话内提交时原子检查"会话是否空闲"，禁止同一会话并发执行。
    if len(prompt.strip()) < 2:
        raise HTTPException(400, "请填写办公任务")
    if conversation_id and not conversation_service.get_conversation(conversation_id):
        raise HTTPException(404, "会话不存在")
    # 先落库创建任务（初始状态 queued），再逐个处理上传文件。
    if exclusive:
        try:
            task = create_task_if_idle(prompt.strip(), settings.agent_mode, conversation_id)
        except RuntimeError as exc:
            # 会话仍有排队/执行中的任务：409，避免两个 Agent 同时写同一会话。
            raise HTTPException(409, str(exc)) from exc
    else:
        task = create_task(prompt.strip(), settings.agent_mode, conversation_id)
    # 会话首轮任务把会话标题更新为任务摘要，方便列表页识别。
    if conversation_id:
        conversation_service.touch_conversation(conversation_id, title=prompt.strip()[:60])
    await _save_attachments(task["id"], files)
    # 任务交给后台执行，接口立即返回；前端再通过事件流跟踪实时进度。
    background_tasks.add_task(run_task, task["id"], prompt.strip())
    return get_task(task["id"])


@router.post("/tasks")
async def submit(background_tasks: BackgroundTasks, prompt: str = Form(...), files: list[UploadFile] = File(default=[])):
    # 表单提交接口：prompt 为任务描述，files 为可选的多份附件。
    # 独立任务接口保持原行为不变（不关联任何会话）。
    return await _handle_submit(background_tasks, prompt, files)


@router.get("/tasks/{task_id}")
def detail(task_id: str):
    # 任务详情：基础信息 + 关联的上传文件列表。
    task = get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    task["files"] = list_files(task_id)
    return task


@router.get("/tasks/{task_id}/events")
async def events(task_id: str, after_id: int = 0):
    # SSE 事件流：after_id 是客户端已收到的最后一条事件 id，用于断线重连后增量续传。
    if not get_task(task_id):
        raise HTTPException(404, "任务不存在")

    async def stream():
        last_id = after_id
        while True:
            # 每次只取比 last_id 更新的事件，避免重复推送。
            batch = get_events(task_id, last_id)
            for item in batch:
                last_id = item["id"]
                yield f"id: {last_id}\nevent: office_event\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            current = get_task(task_id)
            # 任务已完成/失败且当前没有新事件时，发送终止事件并结束流。
            if current and current["status"] in {"completed", "failed"} and not batch:
                yield "event: done\ndata: {}\n\n"
                break
            # 空闲时发送显式 idle 事件（而非裸注释行）：前端可据此确认连接存活，
            # 同时仍保留注释行兼容只认 SSE 注释的代理。
            yield "event: idle\ndata: {\"status\":\"running\"}\n\n"
            yield ": keep-alive\n\n"
            await asyncio.sleep(.8)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


@router.delete("/tasks/{task_id}")
def remove_task(task_id: str):
    """删除单条任务及其关联数据与磁盘文件（最近任务列表/任务记录的删除入口）。

    - 404：任务不存在（重复删除天然幂等）。
    - 409：排队/执行中的任务不允许删除，避免后台执行继续写入孤儿数据。
    - 数据库在单事务中级联清理 task_events/task_files/tasks；
      磁盘上该任务的 uploads/outputs 目录在事务成功后删除，
      删除前 resolve 校验路径必须位于受控根目录内，拒绝目录穿越。
    - 聊天轮（kind='chat'，status='completed'）同样走这里删除。
    """
    task = get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if task["status"] in {"queued", "running", "waiting_approval"}:
        raise HTTPException(409, "任务正在执行或等待审批，完成后再删除")
    counts = delete_task_data(task_id)
    removed = 0
    for base in (UPLOAD_DIR, OUTPUT_DIR):
        target = (base / task_id).resolve()
        root = base.resolve()
        # 路径必须位于受控根目录之下且确实存在，防止任何形式的目录穿越。
        if root in target.parents and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            removed += 1
    return {"task_id": task_id, "deleted": counts, "removed_dirs": removed}


@router.get("/tasks/{task_id}/files")
def outputs(task_id: str):
    # 列出该任务已生成的成果文件（文件名 + 大小），供前端展示下载入口。
    # 优先用登记表里 file_role='agent_output' 的记录，过滤掉 Agent 中途产生的临时文件；
    # 历史任务没有登记记录时回退为目录扫描，保证老数据仍可下载。
    if not get_task(task_id):
        raise HTTPException(404, "任务不存在")
    folder = OUTPUT_DIR / task_id
    if not folder.exists():
        return []
    registered = {item["stored_name"] for item in list_artifacts(task_id)}
    return [{"filename": p.name, "size": p.stat().st_size} for p in folder.iterdir()
            if p.is_file() and (not registered or p.name in registered)]


@router.get("/tasks/{task_id}/download/{filename}")
def download(task_id: str, filename: str):
    # 下载成果文件。
    if not get_task(task_id):
        raise HTTPException(404, "任务不存在")
    # 只取文件名部分，杜绝 ../../ 之类的路径穿越。
    safe = Path(filename).name
    target = (OUTPUT_DIR / task_id / safe).resolve()
    base = (OUTPUT_DIR / task_id).resolve()
    # 双重校验：解析后的路径必须仍在该任务输出目录内，且确实是存在的文件。
    if base not in target.parents or not target.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(target, filename=safe)


# ================ 人工审批（HITL）接口 ================


@router.get("/tasks/{task_id}/approvals")
def pending_approvals(task_id: str):
    """返回任务当前待审批动作；只读取展示，不执行任何工具。"""
    if not get_task(task_id):
        raise HTTPException(404, "任务不存在")
    return approval_service.list_pending_approvals(task_id)


@router.post("/tasks/{task_id}/approvals/{approval_id}")
def decide_approval(task_id: str, approval_id: str, body: ApprovalDecision,
                    background_tasks: BackgroundTasks):
    """人工批准/拒绝后，后台恢复被中断的 Agent 执行（Command(resume=...)）。

    - 404：任务或审批记录不存在（含审批不属于该任务）。
    - 409：审批已处理，或任务已不在等待审批状态——阻止重复点击导致工具重复执行。
    """
    task = get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    approval = approval_service.get_approval(approval_id)
    if not approval or approval["task_id"] != task_id:
        raise HTTPException(404, "审批记录不存在")
    if approval["status"] != "pending":
        raise HTTPException(409, "该审批已处理，不能重复提交")
    if task["status"] != "waiting_approval":
        raise HTTPException(409, "任务当前不在等待审批状态")
    background_tasks.add_task(resume_approved_task, approval_id, body.decision, body.reason)
    return {"approval_id": approval_id, "task_id": task_id,
            "decision": body.decision, "status": "resuming"}


# ================ 多轮会话接口 ================


@router.get("/conversations")
def conversations(status: str = "active"):
    # 会话列表：默认只列活跃会话；status=archived 时返回已归档会话。
    if status not in {"active", "archived"}:
        raise HTTPException(400, "status 只能是 active 或 archived")
    return conversation_service.list_conversations(status)


@router.post("/conversations")
def new_conversation():
    # 创建新会话；标题默认"新会话"，首轮任务提交后自动更新为任务摘要。
    return conversation_service.create_conversation()


@router.get("/conversations/{cid}")
def conversation_detail(cid: str):
    # 会话详情：基础信息 + 会话内全部任务（时间正序），前端按轮渲染对话流。
    item = conversation_service.get_conversation(cid)
    if not item:
        raise HTTPException(404, "会话不存在")
    item["tasks"] = list_conversation_tasks(cid)
    return item


@router.get("/conversations/{cid}/messages")
def conversation_messages(cid: str):
    """把会话轮次展开为标准消息历史（user/assistant），供导出与外部集成使用。

    主项目的任务轮与聊天轮都存储在 tasks 表中，这里按时间顺序派生消息，
    不新增消息表——避免双写导致"任务结果与消息内容"两份数据不一致。
    """
    if not conversation_service.get_conversation(cid):
        raise HTTPException(404, "会话不存在")
    messages = []
    for task in list_conversation_tasks(cid):
        messages.append({"role": "user", "task_id": task["id"], "kind": task.get("kind") or "task",
                         "content": task["prompt"], "created_at": task["created_at"]})
        # 只有已产出结果的轮次才有 assistant 消息；执行中/失败的轮次不伪造回复。
        if task.get("status") == "completed" and task.get("result_text"):
            messages.append({"role": "assistant", "task_id": task["id"], "kind": task.get("kind") or "task",
                             "content": task["result_text"], "created_at": task["updated_at"]})
    return messages


@router.get("/conversations/{cid}/files")
def conversation_files(cid: str):
    """会话聚合成果：汇总该会话所有轮次生成的成果文件，供按会话打包查看/下载。"""
    if not conversation_service.get_conversation(cid):
        raise HTTPException(404, "会话不存在")
    items = []
    for task in list_conversation_tasks(cid):
        folder = OUTPUT_DIR / task["id"]
        if not folder.exists():
            continue
        registered = {entry["stored_name"] for entry in list_artifacts(task["id"])}
        for path in folder.iterdir():
            if path.is_file() and (not registered or path.name in registered):
                items.append({"task_id": task["id"], "filename": path.name,
                              "size": path.stat().st_size, "created_at": task["created_at"]})
    return items


@router.post("/conversations/{cid}/tasks")
async def conversation_submit(cid: str, background_tasks: BackgroundTasks,
                              prompt: str = Form(...), files: list[UploadFile] = File(default=[])):
    # 在会话内提交一轮任务：执行时自动携带会话历史上下文与长期记忆。
    # exclusive=True 保证同一会话同一时刻只有一轮任务在执行。
    return await _handle_submit(background_tasks, prompt, files, conversation_id=cid, exclusive=True)


@router.post("/conversations/{cid}/archive")
def archive_conversation(cid: str, archived: bool = True):
    """归档/恢复会话：只改状态不删数据，归档后从"最近会话"列表隐藏。

    archived=true 归档，false 恢复；接口幂等（重复调用结果一致）。
    """
    if not conversation_service.get_conversation(cid):
        raise HTTPException(404, "会话不存在")
    conversation_service.archive_conversation(cid, archived)
    return {"conversation_id": cid, "status": "archived" if archived else "active"}


@router.delete("/conversations/{cid}")
def remove_conversation(cid: str):
    """删除会话及其全部关联数据与磁盘文件，供前端"删除会话"入口调用。

    - 404：会话不存在（重复删除天然幂等）。
    - 409：会话仍有排队/执行中的任务，避免后台执行写入孤儿数据。
    - 数据库在单事务中级联清理 task_events/task_files/tasks/conversations；
      磁盘上每个任务的 uploads/outputs 目录在事务成功后删除，
      删除前 resolve 校验路径必须位于受控根目录内，拒绝目录穿越。
    """
    from app.services import conversation_service
    if not conversation_service.get_conversation(cid):
        raise HTTPException(404, "会话不存在")
    if conversation_service.count_active_turns(cid) > 0:
        raise HTTPException(409, "会话仍有执行中的任务，完成后再删除")
    # 先取该会话全部任务 id，事务成功后逐个清理磁盘目录。
    task_ids = [item["id"] for item in list_conversation_tasks(cid)]
    counts = conversation_service.delete_conversation_data(cid)

    removed = []
    for task_id in task_ids:
        for base in (UPLOAD_DIR, OUTPUT_DIR):
            target = (base / task_id).resolve()
            root = base.resolve()
            # 路径必须位于受控根目录之下且确实存在，防止任何形式的目录穿越。
            if root in target.parents and target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
                removed.append(target.name)
    return {"conversation_id": cid, "deleted": counts, "removed_dirs": len(removed)}


@router.post("/conversations/{cid}/chat")
async def unified_chat(cid: str, background_tasks: BackgroundTasks,
                       content: str = Form(...), files: list[UploadFile] = File(default=[])):
    """统一对话入口：同一输入框同时承接工作任务与日常聊天，自动识别意图。

    - 意图 = task：复用既有任务执行流程（附件保存、后台执行、SSE 事件、成果验收），
      返回 {"kind":"task","task":…}，前端继续走任务事件流展示。
    - 意图 = chat：注入长期记忆与会话历史即时生成回复，回复按 kind='chat' 存入
      同一会话链路（后续任务轮可引用），返回 {"kind":"chat","reply":…}。
    - 意图 = command：对话式工作台命令——数据查询在后端执行并把摘要作为回复返回；
      界面动作（新建/删除会话、页面导航）返回 {"kind":"action","action":…,"view":…}
      由前端执行。命令轮同样按 kind='chat' 落库，上下文连续。
    带附件的输入直接视为任务（聊天和命令都不需要传文件）。
    """
    conversation = conversation_service.get_conversation(cid)
    if not conversation:
        raise HTTPException(404, "会话不存在")
    content = content.strip()
    if not content:
        raise HTTPException(400, "请输入内容")
    # 意图路由：附件 → 必是任务；纯文本交给意图识别（大模型优先，启发式兜底）。
    intent = "task" if any(f.filename for f in files) else chat_service.classify_intent(content, cid)
    if intent == "task" and len(content) < 2:
        raise HTTPException(400, "请填写办公任务")
    # 会话标题：默认标题时用首条消息命名，之后只刷新活跃时间。
    if conversation["title"] == "新会话":
        conversation_service.touch_conversation(cid, title=content[:60])
    else:
        conversation_service.touch_conversation(cid)
    if intent == "task":
        # 每轮输入都生成结构化可执行任务清单：任务轮的清单 = 本任务的执行计划。
        checklist = chat_service.generate_checklist(content, cid)
        task = await _handle_submit(background_tasks, content, files, cid, exclusive=True)
        update_task(task["id"], plan=json.dumps(checklist, ensure_ascii=False))
        return {"kind": "task", "task": get_task(task["id"])}
    if intent == "command":
        result = chat_service.run_command(content, cid)
        turn = create_task(content, "chat", cid, kind="chat")
        update_task(turn["id"], result_text=result["reply"])
        return {"kind": "action", "action": result["action"], "view": result["view"],
                "reply": result["reply"], "turn": get_task(turn["id"])}
    reply = chat_service.generate_reply(content, cid)
    # 聊天轮落库：kind='chat'，status 直接 completed，result_text 存回复。
    # 任意输入均触发任务清单生成：聊天轮的清单 = 基于该输入拆解的可执行任务步骤。
    checklist = chat_service.generate_checklist(content, cid)
    turn = create_task(content, "chat", cid, kind="chat")
    update_task(turn["id"], result_text=reply, plan=json.dumps(checklist, ensure_ascii=False))
    return {"kind": "chat", "reply": reply, "turn": get_task(turn["id"])}


# ================ 长期记忆接口 ================


@router.get("/memories")
def memories(limit: int = 50, kind: str = ""):
    # 查看长期记忆列表；kind 可按 interaction/preference/fact 筛选。
    return memory_service.list_memories(limit=limit, kind=kind)


@router.post("/memories")
def add_memory(content: str = Form(...), kind: str = Form("preference")):
    # 手动记录用户偏好或关键信息（如"报告统一使用公司模板"）。
    content = content.strip()
    if not content:
        raise HTTPException(400, "记忆内容不能为空")
    if kind not in {"preference", "fact", "interaction"}:
        raise HTTPException(400, "kind 只能是 preference、fact 或 interaction")
    item = memory_service.save_memory(content, kind=kind)
    if not item:
        raise HTTPException(409, "该记忆已存在，不能重复保存")
    return item


@router.delete("/memories/{memory_id}")
def remove_memory(memory_id: int):
    # 删除一条记忆；幂等：不存在的记忆返回 404。
    if not memory_service.delete_memory(memory_id):
        raise HTTPException(404, "记忆不存在")
    return {"deleted": memory_id}