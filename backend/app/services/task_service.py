"""任务数据服务：对 tasks / task_events / task_files 三张表的增删改查封装。

上层（api、agent）只调用这里的函数，不直接写 SQL，
这样表结构变化时只需改这一处。
"""

import json
from datetime import datetime, timezone
from uuid import uuid4
from app.database import get_conn


def now():
    # 统一使用 UTC ISO 格式时间字符串，保证跨时区、可排序、可字符串比较。
    return datetime.now(timezone.utc).isoformat()


def create_task(prompt: str, mode: str, conversation_id: str = "", kind: str = "task"):
    # 生成 UUID 作为任务主键，状态初始化为 queued（排队中）。
    # conversation_id 可空：为空表示独立任务（原有单发流程不变），
    # 非空表示任务归属某个多轮会话。
    # kind：'task'=工作任务轮（走执行流程）；'chat'=聊天轮（即时回复，直接完成）。
    task_id, timestamp = str(uuid4()), now()
    initial_status = "completed" if kind == "chat" else "queued"
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks(id,prompt,status,mode,created_at,updated_at,conversation_id,kind) VALUES(?,?,?,?,?,?,?,?)",
            (task_id, prompt, initial_status, mode, timestamp, timestamp, conversation_id or None, kind))
    if kind == "task":
        # 写一条排队事件，前端事件流会立即看到这条记录。
        add_event(task_id, "queued", "任务已进入队列")
    return get_task(task_id)


def create_task_if_idle(prompt: str, mode: str, conversation_id: str, kind: str = "task"):
    """会话内提交任务：原子检查"当前会话是否空闲"并建任务，避免并发重复执行。

    用 BEGIN IMMEDIATE 在一开始就取得 SQLite 写锁，让"检查活跃任务 + 插入新任务"
    成为一个不可分割的业务步骤——否则两个请求可能同时读到空闲，启动两个 Agent
    同时写同一会话的事件流与成果目录，造成上下文与数据互相污染。

    会话仍有排队/执行中任务时抛 RuntimeError，由接口层转换为 409。
    """
    task_id, timestamp = str(uuid4()), now()
    with get_conn() as conn:
        # 显式取写锁：后续查询与插入在同一写事务内完成。
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT id FROM tasks WHERE conversation_id=? AND status IN ('queued','running') LIMIT 1",
            (conversation_id,)).fetchone()
        if active:
            raise RuntimeError("当前会话仍有任务正在执行，请等待完成后再发送")
        conn.execute(
            "INSERT INTO tasks(id,prompt,status,mode,created_at,updated_at,conversation_id,kind) VALUES(?,?,?,?,?,?,?,?)",
            (task_id, prompt, "queued", mode, timestamp, timestamp, conversation_id, kind))
    add_event(task_id, "queued", "任务已进入队列")
    return get_task(task_id)


def get_task(task_id: str):
    # 查询单个任务；不存在时返回 None，由调用方决定是否抛 404。
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    return dict(row) if row else None


def list_tasks():
    # 按创建时间倒序取最近 60 条，避免列表页数据无限增长。
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 60").fetchall()
    return [dict(row) for row in rows]


def list_conversation_tasks(conversation_id: str):
    # 按会话查任务，按时间正序返回，供会话详情页从上到下渲染每轮对话。
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE conversation_id=? ORDER BY created_at", (conversation_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def update_task(task_id: str, **values):
    # 白名单过滤可更新字段，防止调用方传入任意列名拼进 SQL。
    values = {k: v for k, v in values.items() if k in {"status", "result_text", "error_text", "plan"}}
    values["updated_at"] = now()
    # 根据实际传入的字段动态拼接 SET 子句，值统一走参数化占位符。
    assignments = ",".join(f"{k}=?" for k in values)
    with get_conn() as conn:
        conn.execute(f"UPDATE tasks SET {assignments} WHERE id=?", (*values.values(), task_id))


def delete_task_data(task_id: str) -> dict:
    """单条任务删除：单事务级联清理 task_events / task_files / tasks，返回清理计数。

    只动数据库行，不碰磁盘文件——磁盘目录由路由层在事务成功后清理，
    与删除会话（conversation_service.delete_conversation_data）保持同一模式。
    """
    with get_conn() as conn:
        events = conn.execute("DELETE FROM task_events WHERE task_id=?", (task_id,)).rowcount
        files = conn.execute("DELETE FROM task_files WHERE task_id=?", (task_id,)).rowcount
        approvals = conn.execute("DELETE FROM approvals WHERE task_id=?", (task_id,)).rowcount
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    return {"task_events": events, "task_files": files, "approvals": approvals, "tasks": 1}


def add_event(task_id: str, event_type: str, message: str, payload: dict | None = None):
    # 记录一条执行事件；消息截断到 3000 字符，防止超长内容撑爆数据库。
    # payload 保存结构化补充数据（文件名、审批 ID、验收统计等），便于前端精确渲染。
    with get_conn() as conn:
        conn.execute("INSERT INTO task_events(task_id,event_type,message,payload,created_at) VALUES(?,?,?,?,?)",
                     (task_id, event_type, message[:3000],
                      json.dumps(payload, ensure_ascii=False, default=str) if payload else "", now()))


def get_events(task_id: str, after_id: int = 0):
    # 增量拉取事件：只返回 id 大于 after_id 的记录，按 id 升序保证时序。
    # payload 还原为字典，解析失败时退化为空对象，避免脏数据导致接口 500。
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM task_events WHERE task_id=? AND id>? ORDER BY id",
                            (task_id, after_id)).fetchall()
    events = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.get("payload") or "{}")
        except (ValueError, TypeError):
            item["payload"] = {}
        events.append(item)
    return events


def register_file(task_id: str, filename: str, kind: str, stored_name: str,
                  role: str = "user_upload"):
    # 登记文件元数据：role 区分用户上传件（user_upload）与 Agent 成果件（agent_output）。
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO task_files(task_id,filename,file_kind,stored_name,file_role,created_at) VALUES(?,?,?,?,?,?)",
            (task_id, filename, kind, stored_name, role, now()))


def register_artifact(task_id: str, filename: str, kind: str):
    """登记 Agent 本轮生成的成果文件；同名成果重复生成时覆盖旧记录，避免重复列出。"""
    with get_conn() as conn:
        conn.execute("DELETE FROM task_files WHERE task_id=? AND stored_name=? AND file_role='agent_output'",
                     (task_id, filename))
        conn.execute(
            "INSERT INTO task_files(task_id,filename,file_kind,stored_name,file_role,created_at) VALUES(?,?,?,?,?,?)",
            (task_id, filename, kind, filename, "agent_output", now()))


def list_files(task_id: str, role: str = "user_upload"):
    # 默认只返回用户上传件，保证任务详情/工具检索的语义与改造前一致。
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM task_files WHERE task_id=? AND file_role=? ORDER BY id",
            (task_id, role)).fetchall()
    return [dict(row) for row in rows]


def list_artifacts(task_id: str):
    # 只返回本轮 Agent 生成的成果登记，供成果列表与下载校验使用。
    return list_files(task_id, role="agent_output")


def stats_summary():
    """聚合统计，供前端可视化大屏展示。时间统一换算到本地时区。"""
    from collections import Counter
    from datetime import timedelta
    with get_conn() as conn:
        # 大屏统计只算真实工作任务轮（kind='task'）；日常聊天轮不计入任务量，
        # 否则闲聊几句就会把任务完成率、散点图全部带偏。
        tasks = [dict(r) for r in conn.execute(
            "SELECT id,status,mode,created_at FROM tasks WHERE kind='task'").fetchall()]
        events = [dict(r) for r in conn.execute("SELECT event_type,created_at FROM task_events").fetchall()]

    def local(ts: str) -> datetime:
        # 库里存的是 UTC ISO 字符串，换算成服务器本地时间再统计小时/星期。
        return datetime.fromisoformat(ts).astimezone()

    status_count = Counter(t["status"] for t in tasks)
    mode_count = Counter(t["mode"] for t in tasks)
    event_count = Counter(e["event_type"] for e in events)

    # 近 30 天每日任务量（缺失日期补 0），同时生成每个任务的三维散点坐标。
    base = local(tasks[-1]["created_at"]).date() if tasks else datetime.now(timezone.utc).astimezone().date()
    daily = {str(base - timedelta(days=i)): 0 for i in range(29, -1, -1)}
    event_daily = {str(base - timedelta(days=i)): 0 for i in range(29, -1, -1)}
    for e in events:
        day = str(local(e["created_at"]).date())
        if day in event_daily:
            event_daily[day] += 1
    per_day_seq: Counter = Counter()
    task_points = []
    for t in sorted(tasks, key=lambda x: x["created_at"]):
        dt = local(t["created_at"])
        day = str(dt.date())
        if day in daily:
            daily[day] += 1
            per_day_seq[day] += 1
            task_points.append({"d": 29 - (base - dt.date()).days, "h": dt.hour,
                                "z": per_day_seq[day], "s": t["status"]})

    # 星期 × 小时 矩阵（星期一=0）：任务量、执行事件量。
    task_matrix = [[0] * 24 for _ in range(7)]
    for t in tasks:
        dt = local(t["created_at"])
        task_matrix[dt.weekday()][dt.hour] += 1
    event_matrix = [[0] * 24 for _ in range(7)]
    for e in events:
        dt = local(e["created_at"])
        event_matrix[dt.weekday()][dt.hour] += 1

    total = len(tasks)
    return {
        "totals": {
            "tasks": total,
            "completed": status_count.get("completed", 0),
            "running": status_count.get("running", 0) + status_count.get("queued", 0),
            "failed": status_count.get("failed", 0),
            "events": len(events),
            "completion_rate": round(status_count.get("completed", 0) / total * 100, 1) if total else 0,
        },
        "daily": [{"date": k, "count": v} for k, v in daily.items()],
        "event_daily": [{"date": k, "count": v} for k, v in event_daily.items()],
        "task_points": task_points,
        "task_matrix": task_matrix,
        "event_matrix": event_matrix,
        "modes": dict(mode_count),
        "event_types": dict(event_count),
    }