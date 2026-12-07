# 教学指南

## 教学目标
学生能够完整演示：浏览器提交任务 → FastAPI 创建任务 → SQLite 保存状态 → 后台执行 → SSE 推送事件 → Agent 调用办公工具 → 生成真实 Office 文件 → 程序独立验收 → 用户下载。

## 建议授课顺序
1. 产品体验：先用 Demo 模式跑通网页、上传、任务状态和下载。
2. FastAPI 任务系统：理解为什么不能让 HTTP 请求一直等待 LLM。
3. SSE：前端 EventSource 订阅事件；事件持久化到 SQLite，断线后可按 ID 续读。
4. Office 工具：解析 PDF/DOCX/XLSX/CSV，生成 DOCX/XLSX/PPTX。
5. Deep Agents：主 Agent、Subagents、Planning、Tool Calling。
6. 质量验收：不能相信模型“我已完成”的自我声明，要检查文件是否存在、是否可打开、是否包含有效内容。

## 课堂实验
- 上传 sample_data/sales_sample.csv，要求分析趋势并生成 Excel 与 Word。
- 上传会议记录 TXT，要求提取议题、决议、负责人、期限。
- 生成 6 页 PPT，使用 PowerPoint 打开检查。
- 把 AGENT_MODE 改为 deepagents，比较真实模式和 Demo 模式。
- 配错 API Key，观察失败事件与错误状态。

## 高频面试题
1. 为什么采用后台任务，而不是在创建任务的 HTTP 请求中直接调用模型？
2. SSE 与 WebSocket 的区别？为什么本项目先用 SSE？
3. Deep Agents 与普通 Tool Calling Agent 有什么区别？
4. Subagent 解决什么问题？什么时候不应该委派？
5. 为什么 Office 文件生成要封装成工具？
6. 为什么 Agent 自己说任务完成不等于业务验收通过？
7. 如何防止路径穿越、任意文件读取和密钥泄露？
8. SQLite 事件表相比内存列表有什么优势？
9. 如何增加任务重试、幂等和并发控制？
10. 多用户部署还缺少哪些安全措施？

## 排错
- 使用全新 Python 虚拟环境安装 requirements。
- 检查 `pip show deepagents langchain langgraph`。
- DeepSeek 模型必须支持工具调用；如果服务端不支持 tools，应检查模型名称和账号权限。
- Planning middleware 导入失败时先核对锁定版本，不要混用其他大版本示例。
