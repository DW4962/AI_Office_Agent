import axios from 'axios'
export const http = axios.create({timeout:30000})

// 统一网络异常出口：把后端的标准错误体（code/message/detail/request_id）归一化成
// friendlyMessage，网络不可用也给出明确提示；调用方仍可按原方式读取 response.data.detail。
http.interceptors.response.use(
  (response) => response,
  (error) => {
    const res = error?.response
    if (!res) {
      error.friendlyMessage = '网络异常：无法连接后端服务，请确认服务已启动'
    } else {
      const data = res.data || {}
      error.friendlyMessage = data.message || data.detail
        || (res.status >= 500 ? '服务器内部错误，请稍后重试' : `请求失败（${res.status}）`)
      // 后端返回的追踪 ID 打到控制台，便于定位对应的服务端日志。
      if (data.request_id) console.error(`[request ${data.request_id}] ${res.config?.url}`, data)
    }
    return Promise.reject(error)
  }
)
export interface Task {id:string;prompt:string;status:string;mode:string;created_at:string;updated_at:string;result_text?:string;error_text?:string;conversation_id?:string|null;kind?:string;plan?:string}
// 解析任务轮/聊天轮携带的结构化任务清单（JSON 数组字符串），异常时返回空数组。
export const parsePlan = (t?:Task|null):{title:string;detail:string}[] => {
  if (!t?.plan) return []
  try {const arr = JSON.parse(t.plan); return Array.isArray(arr) ? arr.filter((x:any)=>x&&x.title) : []} catch {return []}
}
export interface EventItem {id:number;task_id:string;event_type:string;message:string;payload?:Record<string,any>;created_at:string}
export async function createTask(prompt:string, files:File[]) {
  const form = new FormData(); form.append('prompt',prompt); files.forEach(f=>form.append('files',f))
  return (await http.post<Task>('/api/tasks',form)).data
}
export async function taskList(){return (await http.get<Task[]>('/api/tasks')).data}
export async function taskDetail(id:string){return (await http.get<Task>(`/api/tasks/${id}`)).data}
// 删除单条任务：后端级联清理该任务的事件/文件登记并删除磁盘上传与成果目录；
// 排队中/执行中的任务返回 409，完成后再删。
export const deleteTask = (id:string) => http.delete(`/api/tasks/${id}`).then(r=>r.data)
export async function outputList(id:string){return (await http.get<{filename:string;size:number}[]>(`/api/tasks/${id}/files`)).data}
export const outputUrl=(id:string,name:string)=>`/api/tasks/${id}/download/${encodeURIComponent(name)}`

// ===== 多轮会话 =====
export interface Conversation {id:string;title:string;created_at:string;updated_at:string;tasks?:Task[]}
export const conversationList = (status:'active'|'archived' = 'active') =>
  http.get<Conversation[]>('/api/conversations', {params:{status}}).then(r=>r.data)
// 归档/恢复会话：只改状态不删数据，归档后从最近会话列表隐藏。
export const archiveConversation = (id:string, archived = true) =>
  http.post(`/api/conversations/${id}/archive`, null, {params:{archived}}).then(r=>r.data)
export const createConversation = () => http.post<Conversation>('/api/conversations').then(r=>r.data)
export const conversationDetail = (id:string) => http.get<Conversation>(`/api/conversations/${id}`).then(r=>r.data)
// 删除会话：后端单事务级联清理消息/任务/事件/文件并删除磁盘目录；
// 会话仍有排队/执行中/等待审批的任务时返回 409，由调用方提示稍后再删。
export const deleteConversation = (id:string) => http.delete(`/api/conversations/${id}`).then(r=>r.data)

// 统一对话入口：同一输入框同时承接工作任务、日常聊天与工作台命令，后端自动识别意图。
// 任务轮返回 {kind:'task', task}（走 SSE 执行流）；聊天轮返回 {kind:'chat', reply, turn}；
// 命令轮返回 {kind:'action', action, view, reply, turn}——数据查询的答案在 reply 里，
// 界面动作（新建/删除会话、页面导航）由前端按 action 执行。
export type UnifiedResult =
    | {kind:'chat'; reply:string; turn:Task}
    | {kind:'task'; task:Task}
    | {kind:'action'; action:string|null; view:string|null; reply:string; turn:Task}
export async function unifiedChat(cid:string, content:string, files:File[]) {
  const form = new FormData(); form.append('content',content); files.forEach(f=>form.append('files',f))
  return (await http.post<UnifiedResult>(`/api/conversations/${cid}/chat`,form)).data
}

// 长期记忆由后端静默沉淀与注入（/api/memories 接口保留），前端不再有独立页面入口。

// ===== 人工审批（HITL）=====
// Agent 在生成 Word/Excel/PPT 前会被中断暂停，任务状态变为 waiting_approval；
// 前端展示审批卡片，由用户明确批准或拒绝后，后端用 Command(resume=...) 恢复执行。
export interface Approval {id:string;task_id:string;conversation_id:string;payload:any;status:string;decision?:string;reason?:string;created_at:string}
export const approvalList = (taskId:string) =>
  http.get<Approval[]>(`/api/tasks/${taskId}/approvals`).then(r=>r.data)
export const decideApproval = (taskId:string, approvalId:string, decision:'approve'|'reject', reason='') =>
  http.post(`/api/tasks/${taskId}/approvals/${approvalId}`, {decision, reason}).then(r=>r.data)

// ===== 会话级数据（消息历史 / 聚合成果）=====
// 消息历史由后端从 tasks 派生，不新增存储；会话成果汇总该会话所有轮次的产出。
export interface ConversationMessage {role:'user'|'assistant';task_id:string;kind:string;content:string;created_at:string}
export const conversationMessages = (cid:string) =>
  http.get<ConversationMessage[]>(`/api/conversations/${cid}/messages`).then(r=>r.data)
export interface ConversationFile {task_id:string;filename:string;size:number;created_at:string}
export const conversationFiles = (cid:string) =>
  http.get<ConversationFile[]>(`/api/conversations/${cid}/files`).then(r=>r.data)

export interface Stats {
  totals:{tasks:number;completed:number;running:number;failed:number;events:number;completion_rate:number}
  daily:{date:string;count:number}[]
  event_daily:{date:string;count:number}[]
  task_points:{d:number;h:number;z:number;s:string}[]
  task_matrix:number[][]
  event_matrix:number[][]
  modes:Record<string,number>
  event_types:Record<string,number>
  files:{count:number;total_size:number;types:{name:string;count:number}[]}
}
export const statsData = () => http.get<Stats>('/api/stats').then(r=>r.data)

export interface FileItem {task_id:string;prompt:string;filename:string;size:number;created_at:string}
export const allFiles = () => http.get<FileItem[]>('/api/files').then(r=>r.data)
