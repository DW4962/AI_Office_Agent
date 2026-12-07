"""Office 文件生成服务：把文本/结构化数据写成真实的 Word、Excel、PPT 文件。

所有函数都返回生成后的路径，便于调用方记录到事件日志。
"""

from pathlib import Path
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor


def make_docx(path: Path, title: str, content: str):
    """把带简易 Markdown 标记的文本渲染成 Word 文档。"""
    doc = Document()
    # 0 级标题作为文档主标题。
    doc.add_heading(title, 0)
    for line in content.splitlines():
        text = line.strip()
        if not text:
            continue
        # 支持三种简易标记：## 一级标题、### 二级标题、- 项目符号。
        if text.startswith("## "):
            doc.add_heading(text[3:], level=1)
        elif text.startswith("### "):
            doc.add_heading(text[4:], level=2)
        elif text.startswith("- "):
            doc.add_paragraph(text[2:], style="List Bullet")
        else:
            doc.add_paragraph(text)
    # 保存前确保父目录存在（任务输出目录通常已建好，这里做兜底）。
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def make_markdown(path: Path, content: str):
    """把 Markdown 原文写成 UTF-8 编码的 .md 文件（保留标题、列表、表格等原始语法）。

    统一用 UTF-8 写入并保留 \n 换行，保证中文内容与 Markdown 语法在各类编辑器中正常显示。
    """
    # 保存前确保父目录存在（任务输出目录通常已建好，这里做兜底）。
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


def make_xlsx(path: Path, rows: list):
    """把二维数组写成 Excel，第一行作为表头，并加上冻结与筛选。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "分析结果"
    # 逐行写入；None 转成空字符串，避免 Excel 里出现 "None" 字样。
    for row in rows:
        ws.append([str(x) if x is not None else "" for x in row])
    # 冻结首行（滚动时表头始终可见），并开启自动筛选。
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    # 按每列最长内容自适应列宽，限制在 12~40 之间，既不会太窄也不会过宽。
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(
            max(max(len(str(c.value or "")) for c in col) + 2, 12), 40)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def make_pptx(path: Path, slides: list):
    """按 [{title, bullets}] 结构生成 PPTX，每页一个标题 + 若干要点。"""
    prs = Presentation()
    # 使用 16:9 宽屏尺寸（13.333 x 7.5 英寸）。
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    # 最多生成 20 页，防止内容过长导致生成缓慢或页数失控。
    for item in slides[:20]:
        # 布局 6 是空白版式，完全用文本框自行排版。
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        title = slide.shapes.add_textbox(Inches(.7), Inches(.5), Inches(12), Inches(1))
        para = title.text_frame.paragraphs[0]
        para.text = str(item.get("title", "办公智能体生成"))
        para.font.size, para.font.bold = Pt(30), True
        para.font.color.rgb = RGBColor(35, 75, 130)  # 深蓝色标题
        body = slide.shapes.add_textbox(Inches(.9), Inches(1.8), Inches(11.5), Inches(5))
        # 每页最多 8 条要点；第一条复用默认段落，其余追加新段落。
        for index, bullet in enumerate(item.get("bullets", [])[:8]):
            p = body.text_frame.paragraphs[0] if index == 0 else body.text_frame.add_paragraph()
            p.text, p.font.size = str(bullet), Pt(20)
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(path)
    return path