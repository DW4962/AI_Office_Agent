"""LangGraph SQLite Checkpointer 单例。

HITL（人工审批）依赖 LangGraph 的 interrupt 机制：
- Agent 在敏感工具前暂停时，执行状态（含中断点）必须持久化，否则无法恢复；
- 审批通过后用 Command(resume=...) 恢复同一个 thread，工具才真正执行。

本项目的每一轮任务都是独立 task，多轮上下文由业务库注入，
因此 thread_id 采用 "task:{task_id}"：同一任务内恢复中断，不跨轮共享状态。
"""

import os
import sqlite3
from threading import Lock

# 限制 checkpoint 反序列化可加载的类型，降低 checkpoint 文件被篡改时的风险。
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
from langgraph.checkpoint.sqlite import SqliteSaver
from app.config import CHECKPOINT_PATH

# 进程级共享连接：SqliteSaver 要求 check_same_thread=False，并发调用需外部串行化。
_conn = sqlite3.connect(str(CHECKPOINT_PATH), check_same_thread=False, timeout=30)
_conn.execute("PRAGMA journal_mode=WAL")
_conn.execute("PRAGMA busy_timeout=30000")
_checkpointer = SqliteSaver(_conn)
_checkpointer.setup()

# 单进程串行锁：保护共享 SQLite 连接；多 worker 部署需改为支持并发的 Checkpointer。
_invoke_lock = Lock()


def get_checkpointer():
    """返回进程级 Checkpointer 单例。"""
    return _checkpointer


def get_invoke_lock():
    """返回保护共享 Checkpointer 连接的进程内锁（非分布式锁）。"""
    return _invoke_lock


def thread_config(task_id: str) -> dict:
    """构造稳定 thread_id：同一任务的中断与恢复必须落在同一线程。"""
    return {"configurable": {"thread_id": f"task:{task_id}"}}
