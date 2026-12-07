import { createApp } from 'vue'
import ElementPlus, { ElMessage } from 'element-plus'
import 'element-plus/dist/index.css'
import './style.css'
import App from './App.vue'

const app = createApp(App)
app.use(ElementPlus)

// ===== 前端全局异常出口 =====
// 覆盖三类未被业务 catch 的异常：Vue 组件渲染/生命周期异常、未处理的 Promise 拒绝、
// 全局脚本错误。统一记录到控制台并给出用户可理解的提示，避免静默失败。
// 相同文案 3 秒内只提示一次，防止异常风暴刷屏。
const recent = new Map<string, number>()

function notify(message: string) {
  const now = Date.now()
  if (now - (recent.get(message) || 0) < 3000) return
  recent.set(message, now)
  ElMessage.error(message)
}

app.config.errorHandler = (err, _instance, info) => {
  console.error('[vue-error]', info, err)
  notify('页面操作出现异常，如持续出现请刷新重试')
}

window.addEventListener('unhandledrejection', (event) => {
  const reason: any = event.reason
  console.error('[unhandledrejection]', reason)
  // axios 拦截器已规范化：优先用 friendlyMessage，其次用后端 message。
  notify(reason?.friendlyMessage || reason?.response?.data?.message || '操作失败，请稍后重试')
})

window.addEventListener('error', (event) => {
  // 资源加载失败（img/script）也会触发 error，没有 message 时跳过，避免误报。
  if (!event.message) return
  console.error('[window-error]', event.message, event.filename, event.lineno)
  notify('页面出现异常，请刷新后重试')
})

app.mount('#app')
