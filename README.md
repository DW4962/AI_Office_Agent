# 智办公 AI Office Agent

Vue 3 + FastAPI + Deep Agents 的全栈办公智能体教学项目。

## 能力
- 自然语言提交办公任务
- 上传 PDF / DOCX / XLSX / CSV / TXT / MD
- 文档总结与撰写、Excel 数据分析、PPT 制作、会议纪要、业务审查、联网研究
- Deep Agents 主 Agent + 专业 Subagents
- SSE 实时执行事件、SQLite 任务记录、成果文件下载
- Demo 模式：无 API Key 也能运行前后端并验证文件生成链路

## 环境
Python 3.11+，Node.js 20+。

## 后端启动
```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env .env
uvicorn app.main:app --reload --port 8000
```
macOS/Linux 激活虚拟环境使用 `source .venv/bin/activate`，复制配置文件使用 `cp .env.example .env`。

默认 `AGENT_MODE=demo`，可直接体验。真实模式在 `.env` 中配置：
```env
AGENT_MODE=deepagents
DEEPSEEK_API_KEY=你的Key
DEEPSEEK_MODEL=deepseek-chat
DEEPSEEK_BASE_URL=https://api.deepseek.com
TAVILY_API_KEY=你的TavilyKey
```
Tavily Key 可选；不配置时不会提供实时联网搜索工具。

## 前端启动
新开终端：
```bash
cd frontend
npm install
npm run dev
```
访问 Vite 输出地址，通常为 http://localhost:5173。API 文档：http://127.0.0.1:8000/docs。

## 运行示例
- “请根据我上传的会议记录生成正式会议纪要，提取决议、负责人和截止时间。”
- “分析我上传的销售 Excel，找出销售额下降的原因，并生成分析表和 Word 报告。”
- “根据产品资料制作一份 8 页产品介绍 PPT。”
- “审查合同，列出风险条款、原文依据和需要人工复核的事项。”

## 重要说明
Demo 模式生成模板演示文档，不调用大模型。只有 `AGENT_MODE=deepagents` 且配置了 DeepSeek Key 才调用真实 Agent。
后端不开放任意 shell，也不把服务器项目目录交给 Agent。文件工具只访问当前任务上传目录及成果目录。
合同审查仅供辅助阅读，不能代替律师意见。此项目是教学基线，生产环境还需认证授权、租户隔离、限流、病毒扫描、人工审批和安全审计。
