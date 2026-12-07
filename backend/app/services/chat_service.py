"""统一对话入口的意图识别、聊天回复与对话式工作台命令引擎。

工作台同一输入框三合一：
- 工作任务（task）：走 Agent 执行流程，交付文件成果；
- 日常聊天（chat）：自然对话回应；
- 工作台命令（command）：自然语言直接调用工作台功能——
  数据查询类（任务/统计/记忆摘要）在后端执行并把结果作为回复返回；
  界面动作类（新建/删除会话、页面导航）返回 action 由前端执行。
命令轮与聊天/任务轮存入同一会话链路，上下文连续不断裂。
"""

import json
import urllib.request

from app.config import settings
from app.services.conversation_service import build_context_block
from app.services.memory_service import build_memory_block

# 启发式任务关键词：覆盖常见办公指令动词与交付物名词。
# 仅在大模型不可用时兜底，词语表保持保守——宁可把模糊输入判成任务也不误伤聊天。
TASK_KEYWORDS = (
    "生成", "写一", "写个", "撰写", "制作", "创建", "设计", "整理", "汇总", "统计",
    "分析", "总结", "翻译", "润色", "改写", "处理", "导出", "转换",
    "报告", "文档", "周报", "月报", "日报", "简历", "合同", "通知", "方案", "计划",
    "提纲", "摘要", "演讲", "邮件", "表格", "图表", "幻灯片", "ppt", "word", "excel",
    "docx", "xlsx", "pdf", "会议纪要", "考勤", "预算", "清单", "日程",
)

# 明确的闲聊信号词，命中时优先判为聊天（覆盖任务关键词误伤的场合）。
CHAT_KEYWORDS = (
    "你好", "您好", "在吗", "谢谢", "再见", "拜拜", "你是谁", "你叫什么", "你会什么",
    "聊聊", "聊天", "笑话", "哈哈", "心情", "无聊", "陪我", "讲个", "天气", "早安", "晚安",
)

# ===== 对话式工作台命令 =====
# 界面动作类：后端返回 action 由前端执行（避免后端直接建会话导致重复创建）。
# 查询类：后端直接执行并生成摘要回复。
COMMANDS: dict[str, tuple[str, ...]] = {
    "new_conversation": ("新建会话", "新会话", "开个新会话", "开新会话", "换个新会话"),
    "delete_conversation": ("删除会话", "删掉会话", "删了会话", "删除当前会话",
                            "删除这个会话", "删掉这个会话", "删了当前会话"),
    "navigate:dashboard": ("打开大屏", "打开可视化大屏", "看看大屏", "切换到大屏", "去大屏", "打开可视化"),
    "navigate:tasks": ("打开任务记录", "看看任务记录", "切换到任务记录", "去任务记录", "打开任务页"),
    "navigate:files": ("打开文件", "打开文件与成果", "切换到文件", "去文件页", "打开成果"),
    "navigate:workspace": ("回到工作台", "打开工作台", "切换到工作台", "去工作台"),
    "query:tasks": ("任务列表", "看看任务", "我的任务", "最近任务", "有哪些任务"),
    "query:stats": ("多少任务", "几条任务", "任务统计", "完成率", "统计一下", "任务有多少", "任务概况"),
    "query:memories": ("我的记忆", "有哪些记忆", "看看记忆", "记忆列表"),
}


def match_command(content: str) -> str | None:
    """按关键词匹配工作台命令，返回命令名（如 'navigate:dashboard'）或 None。

    dict 保持声明顺序即优先级顺序：界面动作在前、数据查询在后。
    """
    text = content.strip().lower()
    for name, words in COMMANDS.items():
        if any(word in text for word in words):
            return name
    return None


def _llm_available() -> bool:
    # 只有 deepagents 模式且配置了 Key 才走真实大模型；demo 模式全程本地降级。
    return settings.agent_mode.lower() == "deepagents" and bool(settings.deepseek_api_key)


def _chat_completion(system: str, user: str, max_tokens: int = 800) -> str | None:
    """直连 DeepSeek Chat API（标准 OpenAI 兼容协议，stdlib 实现，零新增依赖）。

    返回文本或 None（网络/协议失败时由调用方降级），超时 30 秒防止拖死请求。
    """
    payload = json.dumps({
        "model": settings.deepseek_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.3 if "意图" in system else 0.5,
        "max_tokens": max_tokens,
    }).encode()
    request = urllib.request.Request(
        f"{settings.deepseek_base_url.rstrip('/')}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {settings.deepseek_api_key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read())
            return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip() or None
    except Exception:
        # 网络/鉴权/解析失败一律降级，不向上抛——统一入口必须永远有响应。
        return None


def classify_intent(content: str, conversation_id: str = "") -> str:
    """判定输入是工作任务（task）、日常聊天（chat）还是工作台命令（command）。

    优先级：明确闲聊信号 > 命令关键词 > 大模型判定 > 任务关键词启发式 > 默认聊天。
    带附件的输入直接判为任务（聊天和命令都不需要传文件）。
    """
    text = content.strip()
    lower = text.lower()
    if any(word in lower for word in CHAT_KEYWORDS) and len(text) <= 60:
        return "chat"
    if match_command(text):
        return "command"
    if not _llm_available():
        return "task" if any(word in lower for word in TASK_KEYWORDS) else "chat"
    # 大模型判定：task/chat/command 三分类，只要求输出单个单词。
    context_hint = f"\n会话历史摘要：\n{build_context_block(conversation_id, max_turns=4)}" if conversation_id else ""
    answer = _chat_completion(
        "你是意图分类器。判断用户输入属于哪种：'办公工作任务'（task，需要产出文档/表格/报告等成果），"
        "'日常聊天'（chat，问候、闲聊、咨询、情感交流），还是'工作台命令'（command，要求系统执行界面操作"
        "或数据查询，如打开大屏、新建会话、删除会话、查看任务统计、列出记忆）。"
        "只输出一个单词：task、chat 或 command。示例：\n"
        "'帮我写一份周报' → task\n'今天天气怎么样' → chat\n'你好呀' → chat\n"
        "'把上一轮的报告改成PPT' → task\n'打开可视化大屏' → command\n'现在有多少任务' → command",
        text + context_hint, max_tokens=8)
    if answer and answer.strip().lower() in {"task", "chat", "command"}:
        result = answer.strip().lower()
        # LLM 判为命令但关键词匹配不上具体命令时，降级为聊天自然回应。
        if result == "command" and not match_command(text):
            return "chat"
        return result
    return "task" if any(word in lower for word in TASK_KEYWORDS) else "chat"


def run_command(content: str, conversation_id: str) -> dict:
    """执行工作台命令，返回 {'action':…, 'view':…, 'reply':…}。

    - 界面动作类（new/delete_conversation、navigate:x）：reply 为说明文案，
      实际操作由前端按 action 执行（后端不直接建/删，避免与用户确认流程冲突）。
    - 数据查询类（query:x）：后端直接查询业务库并生成摘要回复。
    """
    command = match_command(content) or "query:stats"
    if command == "new_conversation":
        return {"action": "new_conversation", "view": None,
                "reply": "好的，正在为你新建一个会话。"}
    if command == "delete_conversation":
        return {"action": "delete_conversation", "view": None,
                "reply": "删除会话会连同聊天记录、执行事件和成果文件一并清除，确认后才会执行。"}
    if command.startswith("navigate:"):
        view = command.split(":", 1)[1]
        view_name = {"dashboard": "可视化大屏", "tasks": "任务记录", "files": "文件与成果",
                     "workspace": "智能工作台"}.get(view, view)
        return {"action": "navigate", "view": view,
                "reply": f"好的，已为你打开{view_name}。"}
    # 数据查询类：直接读业务库生成摘要，让用户在对话里就能拿到答案。
    if command == "query:tasks":
        from app.services.task_service import list_tasks
        tasks = list_tasks()
        if not tasks:
            return {"action": None, "view": None, "reply": "当前还没有任何工作任务。发一条工作消息即可开始第一单。"}
        lines = [f"最近 {len(tasks)} 条任务："]
        status_text = {"queued": "排队中", "running": "执行中",
                       "completed": "已完成", "failed": "失败"}
        for item in tasks[:5]:
            lines.append(f"- {status_text.get(item['status'], item['status'])}：{item['prompt'][:40]}")
        if len(tasks) > 5:
            lines.append(f"……以及另外 {len(tasks) - 5} 条，可在「任务记录」页查看全部。")
        return {"action": None, "view": None, "reply": "\n".join(lines)}
    if command == "query:stats":
        from app.services.task_service import stats_summary
        totals = stats_summary()["totals"]
        reply = (f"任务概况：共 {totals['tasks']} 个任务，其中已完成 {totals['completed']} 个、"
                 f"进行中 {totals['running']} 个、失败 {totals['failed']} 个，完成率 {totals['completion_rate']}%。")
        return {"action": None, "view": None, "reply": reply}
    if command == "query:memories":
        from app.services.memory_service import list_memories
        memories = list_memories(limit=10)
        if not memories:
            return {"action": None, "view": None,
                    "reply": "目前还没有长期记忆。你的偏好与关键信息会随任务执行自动沉淀，之后我会默默引用。"}
        kind_text = {"interaction": "交互沉淀", "preference": "用户偏好", "fact": "关键信息"}
        lines = [f"最近 {len(memories)} 条记忆："]
        for item in memories:
            lines.append(f"- [{kind_text.get(item['kind'], item['kind'])}] {item['content'][:60]}")
        return {"action": None, "view": None, "reply": "\n".join(lines)}
    return {"action": None, "view": None, "reply": "这个操作我暂时还不支持，可以直接在左侧菜单里完成。"}


def _fallback_checklist(content: str) -> list[dict]:
    """demo 模式 / LLM 失败时的确定性任务清单兜底，保证每轮输入都有结构化产出。"""
    return [
        {"title": "理解与拆解需求", "detail": f"明确目标与交付物：{content[:48]}"},
        {"title": "准备输入材料", "detail": "收集所需数据、文档或附件，确认输入完整可用。"},
        {"title": "执行核心处理", "detail": "按顺序完成分析、撰写或制作等核心工作。"},
        {"title": "产出与校验交付物", "detail": "生成成果文件并核对内容质量与完整性。"},
    ]


def generate_checklist(content: str, conversation_id: str = "") -> list[dict]:
    """任意用户输入 → 结构化可执行任务清单（[{title, detail}]）。

    LLM 可用时按上下文生成 3-6 步执行计划；不可用或解析失败时
    降级为确定性四步兜底清单，保证每一轮输入都触发清单生成逻辑。
    """
    if _llm_available():
        context_hint = f"\n会话历史摘要：\n{build_context_block(conversation_id, max_turns=4)}" if conversation_id else ""
        answer = _chat_completion(
            "你是办公任务规划师。基于用户输入，生成结构化、可执行的工作任务清单。"
            "只输出 JSON 数组，不要输出任何其他文字，格式："
            '[{"title":"步骤名（不超过16字，动词开头）","detail":"执行要点（不超过60字）"}]，'
            "3 到 6 项，按执行顺序排列，步骤必须具体可执行。",
            content + context_hint, max_tokens=600)
        if answer:
            try:
                # 剥离可能的 markdown 代码围栏再解析，只接受非空 title 的字典项。
                text = answer.strip().strip('`')
                text = text[text.index('['): text.rindex(']') + 1]
                items = json.loads(text)
                if isinstance(items, list):
                    plan = [{"title": str(x.get("title", "")).strip()[:40],
                             "detail": str(x.get("detail", "")).strip()[:120]}
                            for x in items if isinstance(x, dict) and str(x.get("title", "")).strip()]
                    if plan:
                        return plan
            except (ValueError, json.JSONDecodeError):
                pass  # 解析失败走兜底
    return _fallback_checklist(content)


def generate_reply(content: str, conversation_id: str = "") -> str:
    """生成日常聊天回复：注入长期记忆与会话上下文，保持人格一致与承接连贯。"""
    memory_block = build_memory_block()
    context_block = build_context_block(conversation_id, max_turns=6)
    if not _llm_available():
        # demo 模式兜底：确认收到并引导，保证交互不断裂。
        return (f"（演示模式）已收到您的消息：{content[:80]}。"
                "当前系统运行在 demo 模式，完整聊天能力需配置 DEEPSEEK_API_KEY 并切换到 deepagents 模式。"
                "这条消息已记入本会话上下文，切换后可继续沿用。")
    system = ("你是'智办公'工作台里的 AI 助手，定位为专业、可靠的办公助手。"
              "当前消息被判为日常交流，请使用正式、专业、简洁的书面语回复："
              "语气礼貌得体、条理清晰，避免网络用语、语气词（如'呀''啦'）和过度口语化的表达，"
              "回复控制在 3 句话以内。不要输出文档结构，不要主动生成交付物。"
              "如果用户提出了工作需求，可提示直接把需求发送给你即可处理。")
    if memory_block:
        system += f"\n\n{memory_block}"
    user = content if not context_block else f"{context_block}\n\n## 本轮消息\n{content}"
    reply = _chat_completion(system, user, max_tokens=800)
    return reply or "当前网络异常，暂时无法生成回复，请稍后重试。"
