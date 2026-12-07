"""人工审批（HITL）数据服务：approvals 表的增查改封装。

Agent 在敏感工具（生成 Word/Excel/PPT 成果）前会被 LangGraph interrupt 暂停，
本服务把中断请求落库，并在用户明确批准/拒绝后用条件更新保证"同一条审批只处理一次"。
"""

import json
from uuid import uuid4

from app.database import get_conn
from app.services.task_service import now


def create_approval(task_id: str, conversation_id: str, payload: dict) -> str:
    """写入一条 pending 审批，payload 保存框架 interrupt 原始数据（结构化 JSON）。"""
    approval_id = str(uuid4())
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO approvals(id,task_id,conversation_id,payload,status,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (approval_id, task_id, conversation_id or "", json.dumps(payload, ensure_ascii=False, default=str),
             "pending", now()))
    return approval_id


def get_approval(approval_id: str):
    """按主键读取审批记录，payload 还原为字典；不存在返回 None。"""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    try:
        item["payload"] = json.loads(item["payload"])
    except (ValueError, TypeError):
        item["payload"] = {}
    return item


def list_pending_approvals(task_id: str):
    """读取某个任务当前待处理的审批（正常最多一条）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM approvals WHERE task_id=? AND status='pending' ORDER BY created_at",
            (task_id,)).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item["payload"])
        except (ValueError, TypeError):
            item["payload"] = {}
        results.append(item)
    return results


def has_pending(task_id: str) -> bool:
    """任务是否存在待审批记录（用于状态一致性校验）。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM approvals WHERE task_id=? AND status='pending' LIMIT 1",
            (task_id,)).fetchone()
    return row is not None


def resolve_approval(approval_id: str, decision: str, reason: str = "") -> bool:
    """条件更新为已处理：WHERE status='pending' 保证同一条审批只能被第一个请求处理成功。

    返回 False 表示审批不存在或已被处理（并发重复提交不会重复执行工具）。
    """
    if decision not in {"approve", "reject"}:
        raise ValueError("decision 只能是 approve 或 reject")
    with get_conn() as conn:
        cursor = conn.execute(
            "UPDATE approvals SET status='resolved',decision=?,reason=?,resolved_at=? "
            "WHERE id=? AND status='pending'",
            (decision, reason[:1000], now(), approval_id))
    return cursor.rowcount == 1
