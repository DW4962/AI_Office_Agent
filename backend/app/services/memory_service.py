"""长期记忆服务：跨会话周期的用户记忆持久化与注入。

记忆是全局的（当前为单用户本地项目，与 2.2 的 memory_scope 概念一致）：
- 任务启动时：build_memory_block 把最近记忆组装成提示词块，自动注入本轮执行；
- 任务完成后：remember_interaction 自动沉淀本轮"需求 + 结果"摘要；
- 用户偏好 / 关键信息：通过 save_memory(kind='preference'/'fact') 显式记录，
  也可通过 HTTP 接口手动增删查。

记忆跨会话持久保存在 memories 表，重启服务、新建会话后依然生效。
"""

from app.database import get_conn
from app.services.task_service import now  # 复用统一的 UTC ISO 时间函数


def save_memory(content: str, kind: str = "interaction", source_task_id: str = "") -> dict | None:
    """保存一条记忆。content 为空或超长截断；同内容去重避免重复沉淀。

    kind：interaction=自动沉淀的交互摘要，preference=用户偏好，fact=关键信息。
    返回新记忆记录；内容为空或完全重复时返回 None。
    """
    content = content.strip()
    if not content:
        return None
    # 去重：完全相同的记忆不重复保存（自动沉淀在重复演示任务时可能命中）。
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM memories WHERE content=?", (content,)).fetchone()
        if exists:
            return None
        cursor = conn.execute(
            "INSERT INTO memories(content,kind,source_task_id,created_at) VALUES(?,?,?,?)",
            (content[:2000], kind, source_task_id, now()),
        )
        new_id = cursor.lastrowid
    return get_memory(new_id)


def get_memory(memory_id: int):
    # 查询单条记忆；不存在时返回 None。
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    return dict(row) if row else None


def list_memories(limit: int = 50, kind: str = "") -> list[dict]:
    # 最近记忆倒序返回；kind 非空时只返回该类型（前端可按类型筛选）。
    limit = max(1, min(int(limit), 200))
    with get_conn() as conn:
        if kind:
            rows = conn.execute(
                "SELECT * FROM memories WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(row) for row in rows]


def delete_memory(memory_id: int) -> bool:
    # 删除一条记忆；返回 False 表示该记忆不存在（幂等删除）。
    with get_conn() as conn:
        cursor = conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
    return cursor.rowcount == 1


def remember_interaction(prompt: str, result: str, task_id: str) -> dict | None:
    """任务完成后自动沉淀交互摘要（kind='interaction'）。

    摘要同时保留用户需求与执行结果，供后续新会话自动调用；
    长度截断由 save_memory 统一处理。
    """
    summary = f"用户曾要求：{prompt[:200]}。执行结果：{(result or '').strip()[:400]}"
    return save_memory(summary, kind="interaction", source_task_id=task_id)


def build_memory_block(limit: int = 20) -> str:
    """把最近的长期记忆组装成可拼接进提示词的文本块。

    按时间倒序取最近 limit 条，再反转成正序呈现，让模型按记忆形成顺序阅读。
    返回空字符串表示当前没有任何记忆（首次使用），调用方直接跳过。
    """
    memories = list_memories(limit=limit)
    if not memories:
        return ""
    lines = ["## 长期记忆（来自之前会话的用户偏好与关键信息）"]
    for item in reversed(memories):
        lines.append(f"- [{item['kind']}] {item['content']}")
    return "\n".join(lines)
