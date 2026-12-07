"""Agent 工厂：根据配置创建 Deep Agents 主 Agent，并挂载工具与专业子 Agent。

只有 deepagents 模式才会用到本模块；demo 模式完全不触发大模型调用。
"""

from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from app.config import settings
from app.agent.tools import build_tools
from app.agent.checkpointer import get_checkpointer

# 系统提示词：规定主 Agent 的角色、工具使用策略和"不得虚报成果"的约束。
# 注意这段文本会直接进入模型上下文，属于功能的一部分。
SYSTEM_PROMPT = """
你是智办公 AI Office Agent 的总负责人。你的目标是通过真实办公工具交付文件，而不是只给建议。
复杂任务先规划，再按任务类型调用工具或委派专家。
文档任务读取资料后生成 Word；数据任务必须先分析真实 CSV/XLSX，再生成 Excel/报告；
PPT 任务必须调用 PPT 工具；会议纪要提取议题、决议、负责人、截止时间；
用户要求 Markdown / md 格式时必须调用 create_markdown_document 生成真实 .md 文件；
合同审查必须给出原文依据并标记“需人工复核”，不得给出最终法律意见；
联网研究仅在 web_search 工具存在时进行，保留 URL，区分事实、推断和待核实信息。
没有上传资料时应说明基于用户描述工作。不能声称文件已生成，除非工具返回成功。
最终汇报完成内容、文件名、关键结论、限制和待确认事项。
"""

def create_office_agent(task_id: str):
    # 没有 API Key 时直接报错，避免发起注定失败的模型请求。
    if not settings.deepseek_api_key:
        raise RuntimeError("缺少 DEEPSEEK_API_KEY")
    # 通过 OpenAI 兼容协议接入 DeepSeek；temperature 较低以保证输出稳定，
    # timeout / max_retries 控制单次调用最长等待与失败重试次数。
    model = ChatOpenAI(model=settings.deepseek_model, api_key=settings.deepseek_api_key,
                       base_url=settings.deepseek_base_url, temperature=0.2,
                       timeout=90, max_retries=2)
    # 每个任务构建一套绑定该任务目录的工具，实现任务间文件隔离。
    tools = build_tools(task_id)
    # 专业子 Agent 列表：主 Agent 可按任务类型把子任务委派给它们。
    # 每个子 Agent 共享同一套工具，但拥有各自的角色提示词。
    subagents = [
        {"name": "document-specialist", "description": "负责总结、撰写、改写和审查办公文档。",
         "system_prompt": "你是文档专家。读取原始资料，严谨整理内容；交付 Word 时调用 create_word_document，"
                          "交付 Markdown 时调用 create_markdown_document。不得编造。",
         "tools": tools},
        {"name": "data-analyst", "description": "负责 CSV/XLSX 数据统计、趋势分析、异常分析和 Excel 结果。",
         "system_prompt": "你是数据分析专家。必须先调用 analyze_spreadsheet 获取真实数据，再解释口径和局限；需要表格时调用 Excel 工具。",
         "tools": tools},
        {"name": "presentation-specialist", "description": "负责制作结构清晰的演示文稿并生成 PPTX。",
         "system_prompt": "你是 PPT 专家。先设计演示逻辑，再调用 create_powerpoint 生成真实 PPTX。",
         "tools": tools},
        {"name": "meeting-review-specialist", "description": "负责会议纪要、合同辅助审查和需求文档审查。",
         "system_prompt": "你是会议与业务审查专家。提取原文事实、决议、负责人和期限；合同风险需人工复核。必要时生成 Word。",
         "tools": tools},
        {"name": "research-specialist", "description": "负责公开资料研究、竞品调研和来源整理。",
         "system_prompt": "你是研究专家。仅在 web_search 存在时实时搜索，保留 URL；无搜索工具时不得假装联网。",
         "tools": tools},
        {"name": "pdf-document-specialist",
         "description": "负责 PDF 长文档的阅读、要点提炼、条款定位与引用整理。",
         "system_prompt": "你是 PDF 文档专家。阅读 PDF 时依据页码标记（[第 N 页]）定位内容，"
                          "输出结论必须标注页码来源；扫描件无可提取文本时明确说明并建议改用可检索版本，不得编造原文。",
         "tools": tools}
    ]
    # 组装主 Agent：模型 + 工具 + 系统提示词 + 子 Agent。
    # 注意：deepagents 0.7.x 的 create_deep_agent 默认已内置 TodoList/Planning 中间件，
    # 再显式传入同类实例会触发 langchain 的"重复中间件"断言（任务直接失败），
    # 因此这里不再额外传 middleware，规划能力由 deepagents 默认提供。
    # interrupt_on + checkpointer：Office 成果生成工具执行前暂停，等待用户人工审批。
    # 没有 checkpointer 就无法保存中断点，审批通过后也无法恢复执行。
    return create_deep_agent(model=model, tools=tools, system_prompt=SYSTEM_PROMPT,
                             subagents=subagents,
                             interrupt_on={
                                 "create_word_document": True,
                                 "create_excel_workbook": True,
                                 "create_powerpoint": True,
                             },
                             checkpointer=get_checkpointer())