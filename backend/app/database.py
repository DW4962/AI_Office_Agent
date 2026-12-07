"""数据库访问层：SQLite 连接管理与建表。

对外只暴露 get_conn() 上下文管理器和 init_db()，
业务层（services/）通过 `with get_conn() as conn:` 完成所有读写。
"""

import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


# @contextmanager 把生成器函数改造成可用 with 的对象：
# 进入 with 时执行到 yield，退出时继续执行 yield 之后的代码。
@contextmanager
def get_conn():
    # timeout=30：SQLite 同一时刻只允许一个写事务，并发写时最多等 30 秒锁，
    # 超时会抛 "database is locked"。
    conn = sqlite3.connect(DB_PATH, timeout=30)
    # 让查询结果支持按列名取值（row["status"]），也方便 dict(row) 转 JSON。
    conn.row_factory = sqlite3.Row
    try:
        yield conn  # 把连接交给 with 代码块使用
        conn.commit()  # with 块正常结束时提交事务
    finally:
        conn.close()  # 无论成功还是异常，都关闭连接；未提交的事务由 SQLite 自动回滚


def init_db():
    """建表；IF NOT EXISTS 保证服务重复启动时幂等，不会报错也不会清空数据。"""
    with get_conn() as conn:
        # 任务主表：一条记录对应一次用户提交的办公任务。
        conn.execute("""CREATE TABLE IF NOT EXISTS tasks(
            id TEXT PRIMARY KEY, prompt TEXT NOT NULL, status TEXT NOT NULL,
            mode TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            result_text TEXT DEFAULT '', error_text TEXT DEFAULT '')""")
        # 任务事件表：记录执行过程中的日志（排队、规划、工具调用、报错等），
        # 前端通过 SSE 按 id 增量拉取，id 自增保证顺序。
        conn.execute("""CREATE TABLE IF NOT EXISTS task_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
            event_type TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL)""")
        # 任务文件表：记录上传文件的原始名、类型和磁盘上的存储名（带随机前缀防重名）。
        conn.execute("""CREATE TABLE IF NOT EXISTS task_files(
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
            filename TEXT NOT NULL, file_kind TEXT NOT NULL,
            stored_name TEXT NOT NULL, created_at TEXT NOT NULL)""")
        # 多轮会话表：一条记录对应一个连续对话，任务通过 conversation_id 归属到会话。
        conn.execute("""CREATE TABLE IF NOT EXISTS conversations(
            id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '新会话',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        # 长期记忆表：跨会话持久化的用户偏好与关键信息记录，
        # 新任务启动时自动注入，任务完成后自动沉淀本轮交互摘要。
        conn.execute("""CREATE TABLE IF NOT EXISTS memories(
            id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'interaction', source_task_id TEXT DEFAULT '',
            created_at TEXT NOT NULL)""")
        # 向前兼容迁移：为旧库的 tasks 表补 conversation_id 列（可空，旧任务为独立任务）。
        # 用"检查列是否存在再 ALTER"的方式，兼容不同版本的 SQLite 文件。
        task_columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "conversation_id" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN conversation_id TEXT")
        # 统一对话入口迁移：kind 区分轮次类型——'task'=工作任务轮，'chat'=日常聊天轮。
        # 聊天轮复用 tasks 表存储（prompt=用户消息，result_text=回复），这样会话上下文、
        # 统计接口和会话详情无需新增表即可完整承接两种轮次。
        if "kind" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        # 结构化任务清单：每轮输入由 AI 生成的可执行步骤清单（JSON 数组字符串），轮次卡片直接渲染。
        if "plan" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN plan TEXT DEFAULT ''")
        # 事件结构化载荷：文件名、审批编号、验收统计等，供前端精确渲染。
        event_columns = {row[1] for row in conn.execute("PRAGMA table_info(task_events)").fetchall()}
        if "payload" not in event_columns:
            conn.execute("ALTER TABLE task_events ADD COLUMN payload TEXT DEFAULT ''")
        # 会话归档状态：旧库会话全部视为 active，行为与改造前一致。
        conversation_columns = {row[1] for row in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        if "status" not in conversation_columns:
            conn.execute("ALTER TABLE conversations ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        # 文件角色：区分"用户上传件"与"Agent 成果件"。
        # 旧库已有记录全部是上传件，默认值 user_upload 与历史语义一致。
        file_columns = {row[1] for row in conn.execute("PRAGMA table_info(task_files)").fetchall()}
        if "file_role" not in file_columns:
            conn.execute("ALTER TABLE task_files ADD COLUMN file_role TEXT NOT NULL DEFAULT 'user_upload'")
        # 会话与记忆的常用查询索引：按时间取最近会话 / 按时间倒序取最近记忆。
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_conversation ON tasks(conversation_id, created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_created ON memories(id DESC)")
        # 人工审批表：Agent 在敏感工具（生成 Word/Excel/PPT/Markdown）前暂停时写入，
        # payload 保存框架 interrupt 数据，审批通过后用 Command(resume=...) 恢复执行。
        conn.execute("""CREATE TABLE IF NOT EXISTS approvals(
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL, conversation_id TEXT DEFAULT '',
            payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            decision TEXT DEFAULT '', reason TEXT DEFAULT '',
            created_at TEXT NOT NULL, resolved_at TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_approvals_task ON approvals(task_id, status)")