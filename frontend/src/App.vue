<script setup lang="ts">
import {computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, nextTick, watch} from 'vue'
import {ElMessage, ElMessageBox} from 'element-plus'
import {
  Bot,
  Plus,
  MessageSquare,
  MessagesSquare,
  Brain,
  Link2,
  Trash2,
  FolderOpen,
  ClipboardList,
  Gauge,
  FileText,
  ChartNoAxesColumn,
  Presentation,
  Search,
  Paperclip,
  Send,
  Sparkles,
  CheckCircle2,
  Circle,
  ChevronRight,
  ChevronLeft,
  RefreshCw,
  LoaderCircle,
  Download,
  Clock3,
  ShieldCheck,
  Archive,
  ArchiveRestore,
  Menu,
  X
} from 'lucide-vue-next'
// 仪表盘依赖体积较大的 plotly，改成异步加载：首屏不再下载图表库，打开大屏时才加载。
const Dashboard = defineAsyncComponent(() => import('./Dashboard.vue'))
import {
  createTask, taskList, taskDetail, outputList, outputUrl, allFiles, parsePlan,
  conversationList, createConversation, conversationDetail, unifiedChat,
  deleteConversation, deleteTask, approvalList, decideApproval, conversationMessages,
  archiveConversation,
  type Task, type FileItem, type EventItem, type Conversation
} from './api'

const prompt = ref(''), files = ref<File[]>([]), tasks = ref<Task[]>([]), active = ref<Task | null>(null),
    events = ref<EventItem[]>([]), outputs = ref<{ filename: string; size: number }[]>([]),
    fileItems = ref<FileItem[]>([])
const loading = ref(false), mobile = ref(false)
// ===== 会话状态：工作台统一对话（任务 + 聊天共用一条会话链路）=====
const conversations = ref<Conversation[]>([]), wsConv = ref<Conversation | null>(null), wsSending = ref(false),
    wsEvents = ref<EventItem[]>([]), runningTaskId = ref('')
const streamEl = ref<HTMLElement | null>(null)
// 乐观展示：发送瞬间先在对话流中显示用户消息，后端确认落库后再移除本地副本。
const pendingMsg = ref('')
// 多轮对话与长期记忆在后台静默运行：上下文与记忆注入由后端完成，不再有独立页面入口。

type View = 'workspace' | 'conversation' | 'files' | 'tasks' | 'dashboard'
const view = ref<View>('workspace')
let source: EventSource | null = null

const crumb = computed(() => view.value === 'workspace' && active.value ? '任务详情'
    : ({workspace: '智能工作台', conversation: '多轮对话', files: '文件与成果', tasks: '任务记录',
        dashboard: '可视化大屏'} as const)[view.value])

// 会话内已完成轮次：决定"本轮将引用前几轮上下文"提示。

function syncHash(v: View, taskId?: string) {
  // 用 hash 记住当前视图，刷新后不再跳回工作台。
  const target = taskId ? `#/task/${taskId}`
      : v === 'workspace' ? '#/' : v === 'conversation' ? '#/chat' : `#/${v}`
  if (location.hash !== target) history.replaceState(null, '', target)
}

function switchView(v: View) {
  view.value = v
  source?.close()
  active.value = null
  events.value = []
  mobile.value = false
  syncHash(v)
  if (v === 'files') loadFiles()
  if (v === 'tasks') refresh()
  if (v === 'workspace') loadWorkspaceConversation()
}

async function loadFiles() {
  try {
    fileItems.value = await allFiles()
  } catch {
  }
}
const statusText = computed(() => ({
  queued: '排队中',
  running: '执行中',
  waiting_approval: '待审批',
  completed: '已完成',
  failed: '失败'
}[active.value?.status || ''] || '等待任务'))

// 会话流里任务卡片的状态文案。
function statusLabel(s: string) {
  return ({queued: '排队中', running: '执行中', waiting_approval: '待审批',
    completed: '已完成', failed: '失败'} as Record<string, string>)[s] || s
}

// ===== 人工审批：Agent 生成 Office 成果前暂停，由用户明确批准或拒绝 =====
const approving = ref('')

// 重新拉取当前会话详情（审批恢复后状态变化需要同步到界面）。
async function refreshWs() {
  if (wsConv.value) wsConv.value = await conversationDetail(wsConv.value.id)
}

async function decideApprovalFor(t: Task, decision: 'approve' | 'reject') {
  let reason = ''
  if (decision === 'reject') {
    try {
      const result = await ElMessageBox.prompt('请填写拒绝原因（可留空）', '拒绝生成成果', {
        inputPlaceholder: '例如：数据口径不对，请调整后重试',
        confirmButtonText: '确认拒绝', cancelButtonText: '取消'
      })
      reason = (result as any).value || ''
    } catch {
      return // 用户取消，不做任何变更。
    }
  }
  approving.value = t.id
  try {
    const list = await approvalList(t.id)
    const pending = list.find(a => a.status === 'pending')
    if (!pending) {
      ElMessage.warning('该任务没有待审批记录，请刷新后重试')
      return
    }
    await decideApproval(t.id, pending.id, decision, reason)
    ElMessage.success(decision === 'approve' ? '已批准，正在生成成果' : '已拒绝本次生成')
    await refreshWs()
    // 恢复执行是后台异步的：轮询直到任务离开 waiting_approval，最多约 2 分钟。
    for (let i = 0; i < 60; i++) {
      await new Promise(resolve => setTimeout(resolve, 2000))
      if (wsConv.value) await refreshWs()
      if (active.value?.id === t.id) {
        active.value = await taskDetail(t.id)
        outputs.value = await outputList(t.id)
      }
      const current = wsConv.value?.tasks?.find(x => x.id === t.id)
        || (active.value?.id === t.id ? active.value : null)
      if (!current || current.status !== 'waiting_approval') break
    }
  } catch (e: any) {
    if (e?.response?.status === 409)
      ElMessage.warning(e?.response?.data?.detail || '该审批已处理')
    else
      ElMessage.error(e?.response?.data?.detail || '审批提交失败，请重试')
  } finally {
    approving.value = ''
  }
}

async function refresh() {
  try {
    tasks.value = await taskList()
  } catch {
  }
}

// ===== 会话逻辑（工作台统一对话，多轮上下文与长期记忆在后端静默运行）=====
// 归档会话与展开状态：归档只改状态，不删除任何聊天记录与成果。
const archived = ref<Conversation[]>([]), showArchived = ref(false)

async function loadConversations() {
  try {
    conversations.value = await conversationList()
  } catch {
  }
}

async function loadArchived() {
  try {
    archived.value = await conversationList('archived')
  } catch {
  }
}

function toggleArchived() {
  showArchived.value = !showArchived.value
  if (showArchived.value) loadArchived()
}

// 归档/恢复会话：归档当前打开的会话时自动切到下一个活跃会话，避免界面停在已归档项。
async function archiveConv(c: Conversation, archivedFlag: boolean) {
  try {
    await archiveConversation(c.id, archivedFlag)
    if (archivedFlag && wsConv.value?.id === c.id) {
      await loadConversations()
      wsConv.value = conversations.value[0] ? await conversationDetail(conversations.value[0].id) : null
    } else {
      await loadConversations()
    }
    await loadArchived()
    if (!archivedFlag) showArchived.value = true
    ElMessage.success(archivedFlag ? '会话已归档，可从"已归档"中恢复' : '会话已恢复')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败，请重试')
  }
}

// 删除会话：二次确认后调用后端级联清理；工作台正在打开该会话时自动切换到下一个。
async function removeConversation(c: Conversation) {
  try {
    await ElMessageBox.confirm(`确定删除会话「${c.title}」吗？聊天记录、执行事件和成果文件将一并清除，且不可恢复。`, '删除会话',
        {confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'})
  } catch {
    return // 用户取消，不做任何变更。
  }
  try {
    await deleteConversation(c.id)
    await loadConversations()
    if (wsConv.value?.id === c.id) {
      wsConv.value = conversations.value[0] ? await conversationDetail(conversations.value[0].id) : null
    }
    ElMessage.success('会话已删除')
  } catch (e: any) {
    if (e?.response?.status === 409)
      ElMessage.warning(e?.response?.data?.detail || '会话仍有执行中的任务，完成后再删除')
    else
      ElMessage.error(e?.response?.data?.detail || '删除失败，请重试')
  }
}

// 删除单条任务（最近任务列表入口）：级联清理该任务的事件/文件/成果并刷新列表；
// 删除的是当前打开的任务详情时回到工作台继续对话。
async function removeTask(t: Task) {
  try {
    await ElMessageBox.confirm(`确定删除任务「${t.prompt.slice(0, 30)}」吗？执行事件、上传附件和成果文件将一并清除。`, '删除任务',
        {confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'})
  } catch {
    return
  }
  try {
    await deleteTask(t.id)
    if (active.value?.id === t.id) {
      source?.close()
      active.value = null
      events.value = []
      outputs.value = []
      switchView('workspace')
    }
    await refresh()
    if (wsConv.value) wsConv.value = await conversationDetail(wsConv.value.id)
    ElMessage.success('任务已删除')
  } catch (e: any) {
    if (e?.response?.status === 409)
      ElMessage.warning(e?.response?.data?.detail || '任务正在执行，完成后再删除')
    else
      ElMessage.error(e?.response?.data?.detail || '删除失败，请重试')
  }
}

function pick(e: Event) {
  const el = e.target as HTMLInputElement;
  if (el.files) files.value.push(...Array.from(el.files));
  el.value = ''
}

function removeFile(i: number) {
  files.value.splice(i, 1)
}

function template(s: string) {
  prompt.value = s
}

async function openTask(t: Task) {
  source?.close();
  view.value = 'workspace';
  syncHash('workspace', t.id);
  active.value = await taskDetail(t.id);
  events.value = [];
  outputs.value = await outputList(t.id);
  mobile.value = false
  source = new EventSource(`/api/tasks/${t.id}/events`)
  source.addEventListener('office_event', async (e: MessageEvent) => {
    const item = JSON.parse(e.data) as EventItem;
    if (!events.value.some(x => x.id === item.id)) events.value.push(item);
    active.value = await taskDetail(t.id);
    outputs.value = await outputList(t.id);
    await refresh()
  })
  source.addEventListener('done', async () => {
    source?.close();
    active.value = await taskDetail(t.id);
    outputs.value = await outputList(t.id);
    await refresh()
  })
}

// ===== 工作台统一对话：任务与聊天共用同一会话链路 =====

// 打开（或默认选中最新的）工作台会话；没有任何会话时保持空态，首轮发送时自动创建。
async function loadWorkspaceConversation(pickId?: string) {
  if (!conversations.value.length) await loadConversations()
  const target = pickId ? conversations.value.find(c => c.id === pickId)
      : conversations.value[0]
  if (!target) {
    wsConv.value = null
    return
  }
  wsConv.value = await conversationDetail(target.id)
}

async function newWorkspaceConversation() {
  try {
    const c = await createConversation()
    await loadConversations()
    await loadWorkspaceConversation(c.id)
    ElMessage.success('新会话已创建')
  } catch {
    ElMessage.error('创建会话失败，请确认后端已启动')
  }
}

// 主流聊天习惯：Enter 直接发送，Shift+Enter 换行，输入法组词过程不触发发送。
function onEnter(e: KeyboardEvent) {
  if (e.shiftKey || e.isComposing) return
  e.preventDefault()
  submit()
}

// ===== 多轮对话界面：工作台发送消息后自动进入，专注对话本身 =====

// 跳转不重新加载会话、不关闭事件流，保证无卡顿、上下文与执行进度零丢失。
function enterConversation() {
  view.value = 'conversation'
  syncHash('conversation')
}

// 轻量返回：任务事件流保持运行，执行中的任务完成后会话流自动更新。
// 导出会话：调用消息历史接口（后端从 tasks 派生，与界面展示同源），拼成 Markdown 下载。
async function exportConversation() {
  if (!wsConv.value) return
  try {
    const messages = await conversationMessages(wsConv.value.id)
    const lines = [`# ${wsConv.value.title}`, '',
      `> 导出时间：${new Date().toLocaleString('zh-CN', {hour12: false})}，共 ${messages.length} 条消息`, '']
    for (const item of messages) {
      lines.push(item.role === 'user' ? '## 我' : '## 智办公助手', '', item.content, '')
    }
    const blob = new Blob([lines.join('\n')], {type: 'text/markdown;charset=utf-8'})
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${wsConv.value.title || '会话'}.md`
    link.click()
    URL.revokeObjectURL(url)
    ElMessage.success('对话已导出')
  } catch {
    ElMessage.error('导出失败，请稍后重试')
  }
}

function backToWorkspace() {
  view.value = 'workspace'
  syncHash('workspace')
}

// 从侧栏"最近会话"打开某个会话：一个会话只对应一条侧栏条目，进入多轮对话界面。
async function openConversation(c: Conversation) {
  await loadWorkspaceConversation(c.id)
  enterConversation()
  mobile.value = false
}

// 统一提交：后端自动识别意图——任务轮走执行流程（SSE 跟踪），聊天轮即时回复。
// 两种轮次存入同一会话，下一轮的上下文注入同时包含聊天与任务内容，无缝衔接。
async function submit() {
  if (!prompt.value.trim() || wsSending.value) return
  wsSending.value = true
  const content = prompt.value.trim(), pendingFiles = [...files.value]
  try {
    if (!wsConv.value) {
      const c = await createConversation()
      conversations.value = [c, ...conversations.value]
      wsConv.value = c
    }
    wsEvents.value = []
    runningTaskId.value = ''
    // 标准顺序第一步：发送瞬间先把用户输入完整展示在对话流中。
    pendingMsg.value = content
    prompt.value = ''
    files.value = []
    const result = await unifiedChat(wsConv.value.id, content, pendingFiles)
    wsConv.value = await conversationDetail(wsConv.value.id)
    // 后端已确认落库并刷新会话详情，移除本地乐观副本，避免重复显示。
    pendingMsg.value = ''
    // 同步会话列表（首条消息会重命名会话，避免选择器显示旧标题）。
    await loadConversations()
    if (result.kind === 'chat') {
      // 聊天轮：自动进入多轮对话界面继续交流（命令轮留在原页面执行界面动作）。
      enterConversation()
      ElMessage.success('已回复')
    } else if (result.kind === 'action') {
      // 对话式工作台命令：数据查询的答案已在回复气泡里；界面动作在此执行。
      const {action, view, reply} = result
      if (action === 'new_conversation') {
        await newWorkspaceConversation()
        ElMessage.success(reply)
      } else if (action === 'delete_conversation' && wsConv.value) {
        ElMessage.info(reply)
        await removeConversation(wsConv.value)
      } else if (action === 'navigate' && view) {
        switchView(view as View)
        ElMessage.success(reply)
      } else {
        ElMessage.success('已查询')
      }
    } else {
      // 任务轮：自动进入多轮对话界面，卡片内实时滚动最新事件；任务详情页可看完整过程。
      enterConversation()
      runningTaskId.value = result.task.id
      await refresh()
      source?.close()
      source = new EventSource(`/api/tasks/${result.task.id}/events`)
      source.addEventListener('office_event', async (e: MessageEvent) => {
        const item = JSON.parse(e.data) as EventItem
        if (!wsEvents.value.some(x => x.id === item.id)) wsEvents.value.push(item)
        await refresh()
      })
      source.addEventListener('done', async () => {
        source?.close()
        if (wsConv.value) wsConv.value = await conversationDetail(wsConv.value.id)
        await refresh()
        await loadConversations()
        ElMessage.success('任务已完成')
      })
      ElMessage.success('已识别为工作任务，开始执行')
    }
  } catch (e: any) {
    // 发送失败：恢复输入内容与附件，保证用户消息不丢失，并移除乐观气泡。
    prompt.value = content
    files.value = pendingFiles
    ElMessage.error(e?.response?.data?.detail || '发送失败，请确认后端已启动')
  } finally {
    pendingMsg.value = ''
    wsSending.value = false
  }
}

function time(s: string) {
  return new Date(s).toLocaleString('zh-CN', {hour12: false})
}

// 主流聊天习惯：新消息（乐观气泡/新轮次/执行事件）到达时会话流自动滚到底部。
watch([() => wsConv.value?.tasks?.length, () => wsEvents.value.length, pendingMsg], async () => {
  await nextTick()
  streamEl.value?.scrollTo({top: streamEl.value.scrollHeight, behavior: 'smooth'})
})

function icon(type: string) {
  return ['completed', 'artifact', 'validation'].includes(type) ? CheckCircle2
      : ['memory_loaded', 'memory_saved'].includes(type) ? Brain
      : ['context_loaded', 'conversation_updated'].includes(type) ? Link2
      : ['error', 'warning'].includes(type) ? X
      : ['started', 'planning', 'tool'].includes(type) ? LoaderCircle : Circle
}

onMounted(async () => {
  await refresh()
  // 归档数量用于侧栏"已归档"入口展示，启动时同步加载一次。
  await loadArchived()
  await loadConversations() // 侧栏"最近会话"在任何视图下都需要就绪。
  // 刷新后按 hash 恢复上次所在页面（含任务详情）；旧版会话/记忆页统一回到工作台。
  const h = location.hash
  if (h.startsWith('#/task/')) {
    try {
      await openTask(await taskDetail(h.slice(7)))
    } catch {
      history.replaceState(null, '', '#/')
      await loadWorkspaceConversation()
    }
  } else if (h === '#/chat') {
    // 刷新后停留在多轮对话界面，自动接续最近的会话。
    await loadWorkspaceConversation()
    enterConversation()
  } else if (['#/files', '#/tasks', '#/dashboard'].includes(h)) {
    switchView(h.slice(2) as View)
  } else {
    syncHash('workspace')
    // 工作台统一对话：默认接续最近的会话，保证刷新后上下文仍在。
    await loadWorkspaceConversation()
  }
});
onBeforeUnmount(() => {
  source?.close()
})
</script>
<template>
  <div class="shell">
    <aside class="sidebar" :class="{'open':mobile}">
      <div class="brand">
        <div class="brand-icon">
          <Bot :size="23"/>
        </div>
        <div><b>智办公</b><small>AI OFFICE AGENT</small></div>
        <button class="close" @click="mobile=false">
          <X/>
        </button>
      </div>
      <button class="new-task" @click="switchView('workspace');prompt=''">
        <Plus :size="17"/>
        新建办公任务
      </button>
      <div class="nav-label">工作空间</div>
      <div class="nav" :class="{active: view === 'workspace'}" @click="switchView('workspace')">
        <MessageSquare/>
        智能工作台
      </div>
      <div class="nav" :class="{active: view === 'files'}" @click="switchView('files')">
        <FolderOpen/>
        文件与成果
      </div>
      <div class="nav" :class="{active: view === 'tasks'}" @click="switchView('tasks')">
        <ClipboardList/>
        任务记录
      </div>
      <div class="nav" :class="{active: view === 'dashboard'}" @click="switchView('dashboard')">
        <Gauge/>
        可视化大屏
      </div>
      <div class="nav-label history-title">最近会话</div>
      <div class="history">
        <!-- 按会话聚合：一个会话只显示一条条目，进入后进入多轮对话界面 -->
        <div v-for="c in conversations" :key="c.id" class="history-row"
             :class="{selected: wsConv?.id === c.id && view === 'conversation'}">
          <button class="history-open" @click="openConversation(c)"><i class="conv"></i><span>{{ c.title }}</span></button>
          <button class="history-del" title="归档会话" @click.stop="archiveConv(c, true)"><Archive :size="13"/></button>
          <button class="history-del" title="删除会话" @click.stop="removeConversation(c)"><X :size="13"/></button>
        </div>
        <p v-if="!conversations.length">发起对话后显示在这里</p>
        <!-- 已归档会话：默认折叠，展开后可一键恢复，归档不删除任何数据 -->
        <button v-if="archived.length" class="archive-toggle" @click="toggleArchived">
          <ChevronRight :size="12" :class="{rot: showArchived}"/> 已归档 {{ archived.length }}
        </button>
        <div v-show="showArchived" class="archived-list">
          <div v-for="c in archived" :key="c.id" class="history-row archived">
            <span class="history-open"><i class="conv"></i><span>{{ c.title }}</span></span>
            <button class="history-del" title="恢复会话" @click.stop="archiveConv(c, false)"><ArchiveRestore :size="13"/></button>
          </div>
        </div>
      </div>
      <div class="sidebar-foot"><i></i>
        <div><b>办公智能体</b><small>AI 工作台</small></div>
      </div>
    </aside>
    <main>
      <header>
        <button class="menu" @click="mobile=true">
          <Menu/>
        </button>
        <div>工作空间 <span>/</span> <b>{{ crumb }}</b></div>
        <small><i></i> AI 服务工作台</small></header>
      <!-- 工作台 / 多轮对话共用同一会话流；chat-mode 下精简为"顶栏 + 消息区 + 输入框" -->
      <section v-if="(view === 'workspace' || view === 'conversation') && !active"
               class="welcome ws-page" :class="{'chat-mode': view === 'conversation'}">
        <!-- 多轮对话顶栏：返回工作台 + 会话标题（唯一的非对话元素） -->
        <div v-if="view === 'conversation'" class="chat-top">
          <button class="chat-back" @click="backToWorkspace">
            <ChevronLeft :size="15"/> 返回工作台
          </button>
          <div class="chat-title">
            <b>{{ wsConv?.title || '新会话' }}</b>
            <small>{{ wsConv?.tasks?.length || 0 }} 轮对话 · 上下文自动延续</small>
          </div>
          <button v-if="wsConv" class="chat-back" title="把本会话导出为 Markdown 文件" @click="exportConversation">
            <Download :size="14"/> 导出对话
          </button>
        </div>
        <div v-show="view === 'workspace'" class="ws-head">
          <div class="eyebrow"><Sparkles :size="15"/> YOUR AI WORKPLACE</div>
          <h1>让办公工作，<em>交给智能体。</em></h1>
          <p class="desc">同一个输入框：下发任务直接执行成文件成果，日常聊天自然回应——工作与交流无缝切换，上下文全程连续。</p>
          <div class="ws-conv-bar">
            <select class="ws-select" :value="wsConv?.id || ''"
                    @change="loadWorkspaceConversation(($event.target as HTMLSelectElement).value)">
              <option v-for="c in conversations" :key="c.id" :value="c.id">{{ c.title }}</option>
              <option v-if="!conversations.length" value="">新会话（发送首条消息时自动创建）</option>
            </select>
            <button class="ghost-btn" @click="newWorkspaceConversation"><Plus :size="14"/> 新会话</button>
            <button v-if="wsConv" class="ghost-btn danger" title="删除当前会话" @click="removeConversation(wsConv)">
              <Trash2 :size="14"/> 删除会话
            </button>
          </div>
        </div>
        <!-- 会话流只在多轮对话界面渲染；工作台不再显示会话流模块 -->
        <div v-if="view === 'conversation'" class="panel ws-stream">
          <div class="panel-head"><b><MessagesSquare/> 会话流</b>
            <small>{{ wsConv ? `${wsConv.tasks?.length || 0} 轮对话` : '尚未开始' }}</small></div>
          <div class="ws-stream-inner" ref="streamEl">
            <template v-if="wsConv">
              <div v-for="t in wsConv.tasks" :key="t.id">
                <!-- 第一步：每一轮都先完整展示用户输入（右对齐气泡，任务轮与聊天轮一致） -->
                <div class="msg-row me">
                  <div class="msg-bubble user">
                    <p>{{ t.prompt }}</p>
                    <small>{{ time(t.created_at) }}</small>
                  </div>
                  <div class="msg-avatar">我</div>
                </div>
                <!-- 第二步：AI 回复固定渲染顺序：AI头像（正上方）→ 内容 → 任务清单 -->
                <div class="msg-row ai">
                  <div class="ai-head">
                    <div class="msg-avatar">AI</div>
                    <b>智办公助手</b>
                  </div>
                  <!-- 聊天轮：回复气泡 + 工作任务清单 -->
                  <template v-if="t.kind === 'chat'">
                    <div v-if="t.result_text" class="msg-bubble bot">
                      <p>{{ t.result_text }}</p>
                      <small>{{ time(t.created_at) }}</small>
                    </div>
                    <div v-if="parsePlan(t).length" class="plan-card">
                      <div class="plan-title"><ClipboardList :size="13"/> 工作任务清单</div>
                      <div v-for="(p,i) in parsePlan(t)" :key="i" class="plan-item">
                        <span class="plan-idx">{{ i + 1 }}</span>
                        <div><b>{{ p.title }}</b><small>{{ p.detail }}</small></div>
                      </div>
                    </div>
                  </template>
                  <!-- 任务轮：执行卡片（用户输入已在上方气泡展示，卡片内不再重复） -->
                  <div v-else class="task-bubble">
                    <div class="tb-head">
                      <span class="turn-tag"><ClipboardList :size="12"/> 工作任务</span>
                      <span class="status" :class="t.status">{{ statusLabel(t.status) }}</span>
                    </div>
                    <!-- 执行计划：本轮输入触发的结构化任务清单 -->
                    <div v-if="parsePlan(t).length" class="plan-card in-card">
                      <div class="plan-title"><ClipboardList :size="13"/> 执行计划</div>
                      <div v-for="(p,i) in parsePlan(t)" :key="i" class="plan-item">
                        <span class="plan-idx">{{ i + 1 }}</span>
                        <div><b>{{ p.title }}</b><small>{{ p.detail }}</small></div>
                      </div>
                    </div>
                    <div v-if="runningTaskId === t.id && wsEvents.length" class="inline-events">
                      <div v-for="ev in wsEvents.slice(-4)" :key="ev.id" class="event"><i :class="ev.event_type">
                        <component :is="icon(ev.event_type)"/>
                      </i>
                        <div><b>{{ ev.message }}</b><small>{{ time(ev.created_at) }}</small></div>
                      </div>
                    </div>
                    <p v-else-if="runningTaskId === t.id" class="muted"><LoaderCircle class="spin"/> 正在执行，等待事件…</p>
                    <!-- 人工审批：生成 Office 成果前暂停，用户明确批准/拒绝后才继续 -->
                    <div v-if="t.status === 'waiting_approval'" class="approval-box">
                      <p><ShieldCheck :size="14"/> Agent 请求生成 Office 成果文件，需你确认后执行。</p>
                      <div class="approval-actions">
                        <button class="ghost-btn" :disabled="approving === t.id"
                                @click="decideApprovalFor(t, 'reject')">拒绝</button>
                        <button class="primary-btn" :disabled="approving === t.id"
                                @click="decideApprovalFor(t, 'approve')">批准生成</button>
                      </div>
                    </div>
                    <p v-else-if="t.result_text" class="tb-result">{{ t.result_text }}</p>
                    <p v-else-if="t.status === 'failed'" class="error">{{ t.error_text }}</p>
                    <button class="turn-detail" @click="openTask(t)">查看执行过程与成果</button>
                  </div>
                </div>
              </div>
              <!-- 标准交互顺序：用户消息实时展示 → 处理中指示 → 后续 AI 内容 -->
              <div v-if="pendingMsg" class="msg-row me">
                <div class="msg-bubble user">
                  <p>{{ pendingMsg }}</p>
                  <small>已发送</small>
                </div>
                <div class="msg-avatar">我</div>
              </div>
              <div v-if="pendingMsg" class="msg-row ai">
                <div class="ai-head">
                  <div class="msg-avatar">AI</div>
                  <b>智办公助手</b>
                </div>
                <p class="pending-tip"><LoaderCircle class="spin"/> 正在识别意图并生成回复…</p>
              </div>
              <p v-if="!wsConv.tasks?.length && !pendingMsg" class="muted">发送第一条消息：可以是工作任务，也可以直接和我聊天。</p>
            </template>
            <p v-else class="muted">还没有会话。在下方输入任意内容——工作任务或日常聊天——首轮发送时会自动创建会话。</p>
          </div>
        </div>
        <div class="composer unified">
          <textarea v-model="prompt"
                    placeholder="输入工作任务（如：生成一份销售分析报告），或直接和我聊天——Enter 发送，Shift + Enter 换行"
                    @keydown.enter="onEnter" @keydown.ctrl.enter.prevent="submit"/>
          <div v-if="files.length" class="files"><span v-for="(f,i) in files" :key="f.name+i"><FileText
              :size="13"/>{{ f.name }}<button @click="removeFile(i)"><X :size="12"/></button></span></div>
          <div class="composer-foot"><label>
            <Paperclip :size="16"/>
            添加文件<input hidden type="file" multiple accept=".pdf,.docx,.xlsx,.csv,.txt,.md"
                           @change="pick"></label>
            <span class="ctx-hint"><Link2 :size="12"/> 自动识别：任务 / 聊天</span>
            <button class="send" :disabled="!prompt.trim()||wsSending" @click="submit">
              {{ wsSending ? '处理中' : '发送' }}
              <Send :size="15"/>
            </button>
          </div>
        </div>
        <div v-show="view === 'workspace'" class="section-title"><b>常用工作任务模板</b><small>点击填入输入框，可修改</small></div>
        <div v-show="view === 'workspace'" class="cards">
          <button @click="template('请根据我上传的资料，整理一份正式工作报告，包含背景、核心内容、结论和行动建议。')"><i
              class="blue">
            <FileText/>
          </i><b>文档撰写与总结</b><small>阅读资料、总结内容、生成方案和报告</small></button>
          <button
              @click="template('请分析我上传的 Excel 或 CSV 数据，检查缺失值和异常，分析关键指标变化，并生成 Excel 分析结果和 Word 报告。')">
            <i class="green">
              <ChartNoAxesColumn/>
            </i><b>Excel 数据分析</b><small>数据清洗、统计分析、趋势和异常发现</small></button>
          <button
              @click="template('请根据我提供的资料制作一份面向客户的产品介绍 PPT，建议 8 页，包含产品定位、核心功能、应用场景和总结。')">
            <i class="purple">
              <Presentation/>
            </i><b>PPT 演示制作</b><small>规划结构、生成内容、交付可编辑 PPTX</small></button>
          <button @click="template('请根据上传的会议记录生成正式会议纪要，提取议题、决议、负责人、截止日期和待办清单。')"><i
              class="orange">
            <ClipboardList/>
          </i><b>会议纪要整理</b><small>提炼讨论内容、决议和待办事项</small></button>
        </div>
      </section>
      <section v-else-if="view === 'workspace' && active" class="task-layout">
        <div class="task-main">
          <div class="task-heading">
            <div>
              <div class="eyebrow">OFFICE TASK</div>
              <h2>办公任务执行</h2>
              <p>{{ active.prompt }}</p></div>
            <span class="status" :class="active.status">{{ statusText }}</span></div>
          <!-- 任务详情页的人工审批入口 -->
          <div v-if="active.status === 'waiting_approval'" class="approval-box wide">
            <p><ShieldCheck :size="14"/> 智能体已暂停，等待你确认是否生成成果文件。</p>
            <div class="approval-actions">
              <button class="ghost-btn" :disabled="approving === active.id"
                      @click="decideApprovalFor(active, 'reject')">拒绝</button>
              <button class="primary-btn" :disabled="approving === active.id"
                      @click="decideApprovalFor(active, 'approve')">批准生成</button>
            </div>
          </div>
          <div class="panel">
            <div class="panel-head"><b>
              <Sparkles/>
              智能体执行过程</b><small>{{ events.length }} 条事件</small></div>
            <div v-if="!events.length" class="waiting">
              <LoaderCircle class="spin"/>
              等待执行事件…
            </div>
            <div v-else class="event-list">
              <div v-for="ev in events" :key="ev.id" class="event"><i :class="ev.event_type">
                <component :is="icon(ev.event_type)"/>
              </i>
                <div><b>{{ ev.message }}</b><small>{{ time(ev.created_at) }}</small></div>
              </div>
            </div>
          </div>
          <div class="panel">
            <div class="panel-head"><b>
              <FileText/>
              执行结果</b></div>
            <p v-if="active.status==='failed'" class="error">{{ active.error_text }}</p>
            <p v-else-if="active.result_text" class="result">{{ active.result_text }}</p>
            <p v-else class="muted">任务完成后，智能体总结将在这里显示。</p></div>
        </div>
        <aside class="right-col">
          <div class="panel">
            <div class="panel-head"><b>
              <FolderOpen/>
              成果文件</b><small>{{ outputs.length }}</small></div>
            <div v-if="outputs.length" class="output-list"><a v-for="f in outputs" :key="f.filename"
                                                              :href="outputUrl(active.id,f.filename)"><i>
              <FileText/>
            </i><span><b>{{ f.filename }}</b><small>{{ (f.size / 1024).toFixed(1) }} KB</small></span>
              <Download/>
            </a></div>
            <p v-else class="muted">生成的 Word、Excel、PPT 和报告会显示在这里。</p>
          </div>
          <div class="panel info">
            <div class="panel-head"><b>
              <Clock3/>
              任务信息</b></div>
            <label>任务编号</label>
            <p>{{ active.id }}</p><label>创建时间</label>
            <p>{{ time(active.created_at) }}</p><label>执行模式</label>
            <p>{{ active.mode === 'demo' ? 'Demo（未调用大模型）' : 'Deep Agents 真实模式' }}</p></div>
          <button class="back" @click="source?.close();active=null">返回工作台</button>
        </aside>
      </section>
      <section v-else-if="view === 'files'" class="page">
        <div class="page-head">
          <div>
            <div class="eyebrow"><FolderOpen :size="14"/> WORKSPACE FILES</div>
            <h2>文件与成果</h2>
            <p>所有任务生成的可下载成果文件都会汇总在这里。</p>
          </div>
          <button class="ghost-btn" @click="loadFiles"><RefreshCw :size="14"/> 刷新</button>
        </div>
        <div class="panel">
          <div class="panel-head"><b><FolderOpen/> 成果文件</b><small>{{ fileItems.length }} 个</small></div>
          <div v-if="fileItems.length" class="all-files">
            <a v-for="f in fileItems" :key="f.task_id + f.filename" :href="outputUrl(f.task_id, f.filename)">
              <i><FileText/></i>
              <span><b>{{ f.filename }}</b><small>{{ f.prompt }}</small></span>
              <small class="fsize">{{ (f.size / 1024).toFixed(1) }} KB</small>
              <Download/>
            </a>
          </div>
          <p v-else class="muted">暂无成果文件，提交任务并完成后会在这里显示。</p>
        </div>
      </section>
      <section v-else-if="view === 'tasks'" class="page">
        <div class="page-head">
          <div>
            <div class="eyebrow"><ClipboardList :size="14"/> TASK HISTORY</div>
            <h2>任务记录</h2>
            <p>点击任意任务可查看执行过程与成果文件。</p>
          </div>
          <button class="ghost-btn" @click="refresh"><RefreshCw :size="14"/> 刷新</button>
        </div>
        <div class="panel">
          <div class="panel-head"><b><ClipboardList/> 全部任务</b><small>{{ tasks.length }} 条</small></div>
          <div v-if="tasks.length" class="task-table">
            <div v-for="t in tasks" :key="t.id" class="task-row" :class="{clickable:true}" @click="openTask(t)">
              <i :class="t.status"></i>
              <span class="tp">{{ t.prompt }}</span>
              <small class="tm">{{ t.mode === 'demo' ? 'Demo' : 'Deep Agents' }}</small>
              <small class="tt">{{ time(t.created_at) }}</small>
              <span class="task-del" title="删除任务" @click.stop="removeTask(t)"><X :size="13"/></span>
              <ChevronRight/>
            </div>
          </div>
          <p v-else class="muted">暂无任务记录，回到工作台提交第一个任务。</p>
        </div>
      </section>
      <Dashboard v-else/>
    </main>
  </div>
</template>
