"""全局配置模块：集中定义项目路径常量与运行期配置项。

所有其他模块都从这里导入路径（UPLOAD_DIR / OUTPUT_DIR 等）和 settings，
避免路径和配置散落在各处。
"""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
import os

# 当前文件是 backend/app/config.py，向上两级即 backend/ 目录。
# 用 __file__ 而不是当前工作目录，保证从任意目录启动服务时路径都正确。
BACKEND_DIR = Path(__file__).resolve().parents[1]

# 数据根目录：所有运行期产生的文件都放在这里，便于统一清理和备份。
DATA_DIR = BACKEND_DIR / "data"
# 用户上传的原始文件，按任务 id 分目录存放。
UPLOAD_DIR = DATA_DIR / "uploads"
# 智能体生成的成果文件（Word/Excel/PPT），按任务 id 分目录存放。
OUTPUT_DIR = DATA_DIR / "outputs"
# SQLite 数据库文件路径，存放任务、事件、文件记录三张表。
DB_PATH = DATA_DIR / "office_agent.sqlite3"
# LangGraph Checkpointer 独立数据库：保存 Agent 运行状态与 interrupt 中断点。
# 与业务库分离：业务表供前端展示，checkpoint 供框架恢复执行，二者不能互相替代。
CHECKPOINT_PATH = DATA_DIR / "agent_checkpoints.sqlite"
# 运行日志目录：按大小滚动持久化，便于线上问题追溯。
LOG_DIR = DATA_DIR / "logs"

# 模块导入时即创建目录：parents=True 自动补建上级目录，
# exist_ok=True 保证目录已存在时不会报错（服务重复启动也安全）。
for folder in (DATA_DIR, UPLOAD_DIR, OUTPUT_DIR, LOG_DIR):
    folder.mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    """运行期配置，字段值优先从环境变量 / .env 文件读取，取不到则用下面的默认值。"""

    app_name: str = "智办公 AI Office Agent"
    # 运行模式：demo（不调用大模型，只生成演示文件）/ deepagents（真实调用 LLM）
    agent_mode: str = os.getenv("AGENT_MODE", "demo")
    # 允许跨域访问的前端地址，供 CORS 中间件使用
    frontend_origin: str = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
    # DeepSeek 大模型相关配置，为空时无法进入 deepagents 模式
    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    # Tavily 联网搜索 API Key，配置后才向智能体注册 web_search 工具
    tavily_api_key: str = os.getenv("TAVILY_API_KEY", "")
    # 单次任务上传文件总大小上限（单位 MB）
    max_upload_mb: int = os.getenv("MAX_UPLOAD_MB", 20)
    # 日志级别：DEBUG / INFO / WARNING / ERROR / CRITICAL（FATAL 等同 CRITICAL）
    log_level: str = os.getenv("LOG_LEVEL", "INFO")

    # env_file：从 backend/.env 读取配置；
    # extra="ignore"：.env 中多出的键直接忽略，不会导致启动报错；
    # case_sensitive=False：环境变量名大小写不敏感。
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8",
                                      extra="ignore", case_sensitive=False)


# 全局单例：其他模块直接 `from app.config import settings` 使用，避免重复解析 .env。
settings = Settings()