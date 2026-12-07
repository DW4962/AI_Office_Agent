"""文件解析服务：把上传的各类文档转换成纯文本，以及把数据表读成 DataFrame。

供 Agent 工具（read_uploaded_file / analyze_spreadsheet）调用。
"""

from pathlib import Path
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader
import pandas as pd

# 上传扩展名白名单：与 extract_text 支持的解析能力保持一致。
# 路由层与解析层共用这一个常量，避免两处白名单漂移导致"能传不能读"。
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md"}


def extract_text(path: Path, limit: int = 18000) -> str:
    """按扩展名分派到不同解析器，统一返回纯文本。

    limit 限制返回字符数，避免超长文档塞爆大模型的上下文窗口。
    """
    suffix = path.suffix.lower()
    # 纯文本类直接读文件，errors="ignore" 容忍非法编码字符。
    if suffix in {".txt", ".md", ".csv"}:
        return path.read_text(encoding="utf-8", errors="ignore")[:limit]
    # Word：取段落文本，并把表格按 " | " 拼成行，保留表格语义。
    if suffix == ".docx":
        doc = Document(path)
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            parts.extend(" | ".join(cell.text for cell in row.cells) for row in table.rows)
        return "\n".join(parts)[:limit]
    # Excel：read_only 只读模式省内存，data_only 取公式计算后的值而非公式本身；
    # 最多读前 5 个工作表、每个表前 100 行，防止超大表格耗时。
    if suffix == ".xlsx":
        wb = load_workbook(path, read_only=True, data_only=True)
        lines = []
        for ws in wb.worksheets[:5]:
            lines.append(f"[工作表：{ws.title}]")
            for row in ws.iter_rows(max_row=100, values_only=True):
                lines.append(" | ".join("" if v is None else str(v) for v in row))
        return "\n".join(lines)[:limit]
    # PDF：逐页抽取文本，最多取前 25 页；每页加页码标记，
    # 便于模型摘录时标注“第 N 页”，也让用户能回原文定位。
    if suffix == ".pdf":
        pdf = PdfReader(str(path))
        parts = []
        for index, page in enumerate(pdf.pages[:25], start=1):
            text = (page.extract_text() or "").strip()
            parts.append(f"[第 {index} 页]\n{text}" if text else f"[第 {index} 页]（无可提取文本）")
        return "\n\n".join(parts)[:limit]
    raise ValueError(f"暂不支持 {suffix} 文件")


def read_dataframe(path: Path):
    """把 CSV / XLSX 读成 pandas DataFrame，供统计分析使用。"""
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    if path.suffix.lower() == ".xlsx":
        return pd.read_excel(path)
    raise ValueError("只支持 CSV 或 XLSX 数据表")