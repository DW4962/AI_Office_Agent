"""会话数据服务：多轮对话的会话管理与上下文组装。

上层（api、agent）只调用这里的函数，不直接写 SQL。
一个会话（conversation）聚合多轮任务（task），同一会话内的任务
在执行时可以通过 get_conversation_context 拿到之前几轮的
"用户需求 + 执行结果"，从而实现连续上下文交互。
"""

from datetime import datetime, timezone
from uuid import uuid4
from app.database import get_conn


def now():
    # 与 task_service 保持一致：统一 UTC ISO 时间字符串，可排序、可字符串比较。
    return datetime.now(timezone.utc).isoformat()


def create_conversation(title: str = "新会话"):
    # 创建会话：UUID 主键；标题默认"新会话"，首轮任务提交后会被更新为任务摘要。
    conversation_id, timestamp = str(uuid4()), now()
    with get_conn() as conn:
        conn.execute("INSERT INTO conversations(id,title,created_at,updated_at) VALUES(?,?,?,?)",
                     (conversation_id, title[:80], timestamp, timestamp))
    return get_conversation(conversation_id)


def get_conversation(conversation_id: str):
    # 查询单个会话；不存在时返回 None，由调用方决定是否抛 404。
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
    return dict(row) if row else None


def list_conversations(status: str = "active"):
    # 默认只列活跃会话；归档会话单独查询，避免主列表被历史会话淹没。
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM conversations WHERE status=? ORDER BY updated_at DESC LIMIT 60",
            (status,)).fetchall()
    return [dict(row) for row in rows]


def archive_conversation(conversation_id: str, archived: bool = True) -> bool:
    """归档/恢复会话：只改 status，不删任何数据，可随时恢复。

    返回 False 表示会话不存在。
    """
    with get_conn() as conn:
        cursor = conn.execute(
            "UPDATE conversations SET status=?, updated_at=? WHERE id=?",
            ("archived" if archived else "active", now(), conversation_id))
    return cursor.rowcount == 1


def touch_conversation(conversation_id: str, title: str | None = None):
    # 更新会话活跃时间；title 仅在首次提交任务时传入（取任务摘要前 60 字符）。
    with get_conn() as conn:
        if title:
            conn.execute("UPDATE conversations SET title=?,updated_at=? WHERE id=?",
                         (title[:60], now(), conversation_id))
        else:
            conn.execute("UPDATE conversations SET updated_at=? WHERE id=?",
                         (now(), conversation_id))


def get_conversation_context(conversation_id: str, max_turns: int = 6) -> list[dict]:
    """读取会话内最近几轮已完成任务的"需求 + 结果"，按时间正序返回。

    只取 completed 状态的任务：排队/执行中/失败的任务没有可引用的结果。
    max_turns 限制窗口大小，防止超长会话把提示词撑爆（完整历史仍在数据库）。
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, prompt, result_text, created_at FROM tasks "
            "WHERE conversation_id=? AND status='completed' "
            "ORDER BY created_at DESC LIMIT ?",
            (conversation_id, max(1, int(max_turns))),
        ).fetchall()
    # SQL 里倒序取最近 N 轮，返回前反转成时间正序，模型按对话顺序阅读。
    return [dict(row) for row in reversed(rows)]


def build_context_block(conversation_id: str, max_turns: int = 6) -> str:
    """把会话历史组装成可拼接进提示词的文本块。

    返回空字符串表示这是会话的第一轮（或没有可用历史），调用方直接跳过。
    """
    turns = get_conversation_context(conversation_id, max_turns)
    if not turns:
        return ""
    lines = ["## 本会话之前的对话记录（按时间正序，供关联引用）"]
    for index, turn in enumerate(turns, start=1):
        result = (turn["result_text"] or "").strip()
        lines.append(f"### 第 {index} 轮")
        lines.append(f"用户需求：{turn['prompt']}")
        lines.append(f"执行结果：{result[:600] if result else '（无文本结果，请查看成果文件）'}")
    return "\n".join(lines)


def count_active_turns(conversation_id: str) -> int:
    """统计会话内排队/执行中的任务数，删除前用于阻止误删活跃会话。"""
    from app.database import get_conn
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE conversation_id=? AND status IN ('queued','running','waiting_approval')",
            (conversation_id,),
        ).fetchone()
    return int(row["n"])


def delete_conversation_data(conversation_id: str) -> dict:
    """在单事务中级联删除会话及其全部关联数据，返回各表清理数量供审计。

    主项目的轮次就是 tasks（聊天轮/任务轮共用 tasks 表），因此级联顺序为：
    task_events → task_files → tasks → approvals → conversations。
    with 块内所有 DML 同属一个事务，任何一步失败整体回滚，不留孤儿记录。
    """
    from app.database import get_conn
    with get_conn() as conn:
        task_ids = [row["id"] for row in conn.execute(
            "SELECT id FROM tasks WHERE conversation_id=?", (conversation_id,)).fetchall()]
        counts = {"task_events": 0, "task_files": 0, "approvals": 0}
        for task_id in task_ids:
            counts["task_events"] += conn.execute(
                "DELETE FROM task_events WHERE task_id=?", (task_id,)).rowcount
            counts["task_files"] += conn.execute(
                "DELETE FROM task_files WHERE task_id=?", (task_id,)).rowcount
            counts["approvals"] += conn.execute(
                "DELETE FROM approvals WHERE task_id=?", (task_id,)).rowcount
        counts["tasks"] = conn.execute(
            "DELETE FROM tasks WHERE conversation_id=?", (conversation_id,)).rowcount
        counts["conversations"] = conn.execute(
            "DELETE FROM conversations WHERE id=?", (conversation_id,)).rowcount
    return counts
