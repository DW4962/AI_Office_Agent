"""Agent 工具集：把文件读取、数据分析、Office 生成、联网搜索封装成 LLM 可调用的工具。

每个工具都用 @tool 装饰器注册，函数 docstring 会被当作工具的说明交给大模型，
因此这里的 docstring 属于"功能的一部分"，修改会影响模型的选择行为。
"""

from pathlib import Path
import json
from langchain_core.tools import tool
from app.config import UPLOAD_DIR, OUTPUT_DIR, settings
from app.services.task_service import add_event, list_files, register_artifact
from app.services.file_service import extract_text, read_dataframe
from app.services.office_service import make_docx, make_xlsx, make_pptx, make_markdown


def build_tools(task_id: str):
    # 每个任务创建独立目录；Agent 不接触项目目录、.env 或其他用户文件。
    upload_dir = (UPLOAD_DIR / task_id).resolve()
    output_dir = (OUTPUT_DIR / task_id).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    def uploaded_path(filename: str):
        """把用户给的原始文件名解析成磁盘上的真实路径。

        数据库里存的是原始文件名，磁盘文件名带随机前缀，所以需要按记录反查。
        """
        safe = Path(filename).name
        for item in upload_dir.iterdir():
            # 数据库存原始文件名，磁盘文件名前缀为随机 UUID，避免同名覆盖。
            record = next((f for f in list_files(task_id) if f["stored_name"] == item.name and f["filename"] == safe), None)
            if record:
                return item
        return None

    @tool
    def list_uploaded_files() -> str:
        """列出当前任务上传的文件名和类型。"""
        return json.dumps([{"filename": f["filename"], "type": f["file_kind"]} for f in list_files(task_id)], ensure_ascii=False)

    @tool
    def read_uploaded_file(filename: str) -> str:
        """读取当前任务上传的 PDF、Word、Excel、CSV、TXT 或 Markdown 文件。"""
        path = uploaded_path(filename)
        if not path:
            return f"没有找到上传文件：{filename}"
        try:
            # 统一转成纯文本返回给模型，字符上限由 extract_text 内部控制。
            return extract_text(path)
        except Exception as exc:
            # 工具内部异常不抛出，转成字符串返回，让模型知道失败原因并自行调整。
            return f"文件读取失败：{exc}"

    @tool
    def analyze_spreadsheet(filename: str) -> str:
        """分析上传的 CSV 或 XLSX，返回真实行数、字段、缺失值、数值统计和样例。"""
        path = uploaded_path(filename)
        if not path:
            return f"没有找到文件：{filename}"
        try:
            # 让模型基于真实数据统计，而不是凭空编造数字。
            df = read_dataframe(path)
            result = {
                "columns": list(df.columns), "rows": len(df),
                "missing": {str(k): int(v) for k, v in df.isna().sum().items()},
                "numeric_summary": df.describe(include="number").round(2).to_dict(),
                "sample_rows": df.head(10).fillna("").to_dict(orient="records")
            }
            # default=str 兼容日期等非 JSON 原生类型。
            return json.dumps(result, ensure_ascii=False, default=str)
        except Exception as exc:
            return f"数据分析失败：{exc}"

    @tool
    def create_word_document(filename: str, title: str, content: str) -> str:
        """生成 Word 文档；filename 只填文件名，例如 analysis.docx。"""
        # 只取文件名，防止模型给出带路径的文件名写到目录外。
        name = Path(filename).name
        if not name.endswith(".docx"):
            name += ".docx"
        make_docx(output_dir / name, title, content)
        # 登记为 Agent 成果（agent_output），与用户上传件区分后供成果列表展示。
        register_artifact(task_id, name, "docx")
        # 记录成果事件，前端可实时看到文件生成。
        add_event(task_id, "artifact", f"Word 文件已生成：{name}", {"filename": name, "kind": "docx"})
        return f"已生成 Word：{name}"

    @tool
    def create_excel_workbook(filename: str, rows_json: str) -> str:
        """生成 Excel；rows_json 是二维 JSON 数组，第一行作为表头。"""
        name = Path(filename).name
        if not name.endswith(".xlsx"):
            name += ".xlsx"
        # 解析模型传入的 JSON 字符串，并校验必须是二维数组结构。
        rows = json.loads(rows_json)
        if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            return "rows_json 必须是二维数组"
        make_xlsx(output_dir / name, rows)
        register_artifact(task_id, name, "xlsx")
        add_event(task_id, "artifact", f"Excel 文件已生成：{name}", {"filename": name, "kind": "xlsx"})
        return f"已生成 Excel：{name}"

    @tool
    def create_powerpoint(filename: str, slides_json: str) -> str:
        """生成可编辑 PPTX；slides_json 为 [{title:..., bullets:[...]}] 数组。"""
        name = Path(filename).name
        if not name.endswith(".pptx"):
            name += ".pptx"
        slides = json.loads(slides_json)
        if not isinstance(slides, list) or not slides:
            return "slides_json 必须是非空数组"
        make_pptx(output_dir / name, slides)
        register_artifact(task_id, name, "pptx")
        add_event(task_id, "artifact", f"PPT 文件已生成：{name}", {"filename": name, "kind": "pptx"})
        return f"已生成 PPT：{name}，页数 {min(len(slides), 20)}"

    @tool
    def create_markdown_document(filename: str, content: str) -> str:
        """生成 Markdown 文档；filename 只填文件名，例如 销售复盘_总结.md。

        content 必须是完整的 Markdown 原文（可含 # 标题、- 列表、| 表格 |、**加粗** 等语法）。
        用户要求输出 md / Markdown 文件时必须调用本工具，不能只在回复里粘贴文本。
        """
        # 只取文件名，防止模型给出带路径的文件名写到目录外。
        name = Path(filename).name
        if not name.lower().endswith(".md"):
            name += ".md"
        # 空内容直接拒绝，避免产生空壳文件。
        if not content or not content.strip():
            return "content 不能为空，请传入完整的 Markdown 原文"
        make_markdown(output_dir / name, content)
        register_artifact(task_id, name, "md")
        add_event(task_id, "artifact", f"Markdown 文件已生成：{name}", {"filename": name, "kind": "md"})
        return f"已生成 Markdown：{name}"

    # 基础工具：不依赖外部服务，任何模式下都可用。
    tools = [list_uploaded_files, read_uploaded_file, analyze_spreadsheet,
             create_word_document, create_excel_workbook, create_powerpoint,
             create_markdown_document]

    # 联网搜索工具只在配置了 Tavily Key 时才注册，
    # 这样没配 Key 时模型不会调用一个注定失败的工具。
    if settings.tavily_api_key:
        @tool
        def web_search(query: str) -> str:
            """搜索公开网页，返回标题、链接和摘要；研究报告必须保留来源 URL。"""
            from tavily import TavilyClient
            client = TavilyClient(api_key=settings.tavily_api_key)
            result = client.search(query=query, max_results=5)
            # 摘要截断到 1000 字符，控制返回给模型的上下文长度。
            rows = [{"title": x.get("title"), "url": x.get("url"), "content": x.get("content", "")[:1000]}
                    for x in result.get("results", [])]
            add_event(task_id, "tool", f"联网搜索：{query}")
            return json.dumps(rows, ensure_ascii=False)
        tools.append(web_search)

    return tools