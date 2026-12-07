<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref} from 'vue'
import Plotly from 'plotly.js-dist-min'
import {Activity, Waves, TrendingUp} from 'lucide-vue-next'
import {statsData, type Stats} from './api'
import {mockStats} from './mockStats'

const stats = ref<Stats | null>(null)
const demo = ref(false)
const clock = ref('')
const scatterEl = ref<HTMLDivElement>()
const surfaceEl = ref<HTMLDivElement>()
const trendEl = ref<HTMLDivElement>()
// 每张图点击选中的信息，键为图表标识
const sel = ref<Record<string, string>>({})
// 设备姿态：竖屏时提示旋转，并提供"全屏并锁定横屏"（仅部分移动平台支持，失败静默）
const portrait = ref(false)
const tipDismissed = ref(false)
let oriMq: MediaQueryList | null = null
const onOrientation = () => { portrait.value = oriMq?.matches ?? false }

async function fullscreenLandscape() {
  try {
    if (!document.fullscreenElement) await document.documentElement.requestFullscreen()
    await (screen.orientation as any)?.lock?.('landscape')
  } catch {
    // 桌面端/不支持的浏览器无法锁定方向，静默忽略
  }
}
let charts: HTMLElement[] = []
let clockTimer = 0

const WEEK = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const STATUS_NAME: Record<string, string> = {completed: '已完成', running: '执行中', queued: '排队中', failed: '失败'}
const STATUS_COLOR: Record<string, string> = {completed: '#4a8c6d', running: '#5b8bc4', queued: '#c09a4e', failed: '#b06060'}
const CHIP_COLORS = ['#5f8ec7', '#4a8c6d', '#8a9db8', '#c09a4e', '#6b9ab5', '#9c8ec9', '#b06060', '#5da392']

const cards = computed(() => {
  const t = stats.value?.totals, f = stats.value?.files
  return [
    {label: '任务总数', value: String(t?.tasks ?? 0), color: '#5f8ec7'},
    {label: '已完成', value: String(t?.completed ?? 0), color: '#4a8c6d'},
    {label: '完成率', value: (t?.completion_rate ?? 0) + '%', color: '#9c8ec9'},
    {label: '执行事件', value: String(t?.events ?? 0), color: '#6b9ab5'},
    {label: '成果文件', value: String(f?.count ?? 0), color: '#c09a4e'},
    {label: '成果体积', value: fmtSize(f?.total_size ?? 0), color: '#8a9db8'},
  ]
})

function fmtSize(n: number) {
  return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : (n / 1024).toFixed(1) + ' KB'
}

const AXIS_FONT = {color: '#7fd7ea', size: 10}

// Plotly 公共布局：透明背景融入卡片、图例固定右上角、响应式自适应
function baseLayout() {
  return {
    autosize: true,
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: {color: '#7fa8cc', size: 10},
    margin: {l: 40, r: 26, t: 34, b: 8},
    showlegend: true,
    legend: {x: 1, xanchor: 'right', y: 1.06, yanchor: 'bottom',
      bgcolor: 'rgba(10,21,38,.68)', font: {size: 10, color: '#cfe3f7'}, itemsizing: 'trace'},
  }
}

// 场景坐标轴：网格与标题统一暗色科技风
function axis(text: string, extra: Record<string, any> = {}) {
  return {title: {text, font: AXIS_FONT}, gridcolor: '#16314f', zeroline: false,
    showbackground: false, tickfont: {size: 9, color: '#7fa8cc'}, ...extra}
}

const CONFIG = {responsive: true, displaylogo: false, scrollZoom: false, doubleClick: 'reset' as const,
  modeBarButtonsToRemove: ['sendDataToCloud'] as unknown as any}

// 点击选中：plotly_click 回调把命中点的业务信息写入 sel，展示在卡片内
function bindClick(key: string, el: HTMLElement, format: (pt: any) => string) {
  ;(el as any).on('plotly_click', (ev: any) => {
    const pt = ev?.points?.[0]
    if (!pt) return
    sel.value = {...sel.value, [key]: format(pt)}
  })
}

// ===== 自动旋转动画 =====
// 原理：requestAnimationFrame 逐帧用 scene.setCamera 更新相机 eye 绕场景中心环绕。
// 时间驱动保证不同刷新率下转速一致；缓动 = 当前角速度向目标速度按指数逼近；
// 悬停/拖拽把目标速度降为 0（平滑减速），离开后从相机当前位置重新起算，无跳变。
const TAU = Math.PI * 2
// 转速（弧度/秒）：一圈 22s / 26s / 36s，趋势图最慢以保证读数清晰
const SPIN_SPEED: Record<string, number> = {scatter: TAU / 22, surface: TAU / 26, trend: TAU / 36}
interface Spin {
  el: HTMLElement
  angle: number
  radius: number
  z: number
  vel: number
  target: number
  last: number
  raf: number
  n: number
  base: number
  dirty: boolean
  dragging: boolean
  busy: boolean
}
const spins: Spin[] = []
// 全局旋转控制：开关 + 速度倍率（控制按钮使用）
const spinOn = ref(true)
const spinSpeed = ref(1)
const SPIN_STEPS = [0.5, 1, 2]

function applySpin() {
  spins.forEach(s => s.target = spinOn.value ? s.base * spinSpeed.value : 0)
}

function registerSpin(key: string, el: HTMLElement) {
  const scene = (el as any)._fullLayout?.scene
  const eye = scene?.camera?.eye
  if (!scene || !eye) return
  // 本地状态是相机唯一真相源：tick 永不从渲染层读回（relayout 异步生效，
  // 读回会拿到未生效的旧值把本地状态覆盖掉——此前旋转/缩放全部失效的根源）。
  // 用户操作统一通过 plotly_relayout 事件同步进来。
  const st: Spin = {
    el,
    angle: Math.atan2(eye.y, eye.x),
    radius: Math.hypot(eye.x, eye.y),
    z: eye.z,
    vel: 0, target: SPIN_SPEED[key] ?? TAU / 26,
    last: 0, raf: 0, n: 0,
    base: SPIN_SPEED[key] ?? TAU / 26,
    dirty: false, dragging: false, busy: false,
  }
  const resume = () => { st.target = spinOn.value ? st.base * spinSpeed.value : 0 }
  el.addEventListener('pointerenter', () => st.target = 0)   // 悬停暂停
  el.addEventListener('pointerdown', () => { st.target = 0; st.dragging = true }) // 拖拽让位给 Plotly
  el.addEventListener('pointerup', () => { st.dragging = false; resume() })
  // 拖拽中移出图表不恢复；松开按键后才恢复
  el.addEventListener('pointerleave', (ev: PointerEvent) => {
    if (ev.buttons === 0) { st.dragging = false; resume() }
  })
  // 自有滚轮缩放：只调整相机半径（dolly），由旋转循环的 20fps 写入统一提交。
  // Plotly 内部 wheel 缩放已禁用（scrollZoom:false），相机状态完全由本地持有，
  // 无异步同步竞争——这是放大后相机重置回初始位置、缩放卡顿的根治点。
  el.addEventListener('wheel', (e: WheelEvent) => {
    e.preventDefault()
    st.radius = Math.min(4.5, Math.max(0.5, st.radius * Math.exp(e.deltaY * 0.0011)))
    st.dirty = true
  }, {passive: false})
  // 用户拖拽后 Plotly 通过 relayout 事件回传新相机 → 同步本地状态。
  // busy 期间到达的事件是自己写入触发的回声，跳过（回声携带的是略旧的角度，
  // 同步会抹掉 promise 期间推进的增量造成微小抖动）；拖拽时我们不写入，
  // 用户操作产生的事件必然落在非 busy 窗口，不会被误吞。
  ;(el as any).on('plotly_relayout', (ev: any) => {
    if (st.busy) return
    const eye2 = ev?.['scene.camera']?.eye ?? ev?.['scene.camera.eye']
    if (!eye2) return
    st.radius = Math.hypot(eye2.x, eye2.y)
    st.angle = Math.atan2(eye2.y, eye2.x)
    st.z = eye2.z
  })

  const tick = (t: number) => {
    if (!st.last) st.last = t
    const dt = Math.min((t - st.last) / 1000, 0.05)
    st.last = t
    // 元素已卸载时跳过渲染
    if (!st.el.isConnected) {
      st.raf = requestAnimationFrame(tick)
      return
    }
    // 拖拽进行中完全让位给 Plotly 的交互层：不积分、不写入，
    // 避免 relayout 与 Plotly 拖拽相机更新竞争导致拖拽卡死/失效
    if (st.dragging) {
      st.vel = 0
      st.raf = requestAnimationFrame(tick)
      return
    }
    // 缓动逼近目标角速度；无旋转且无缩放请求时跳过渲染，省性能
    if (st.target > 0 || st.vel > 1e-4 || st.dirty) {
      st.vel += (st.target - st.vel) * Math.min(1, dt * 3)
      if (st.vel > 1e-4 || st.dirty) {
        st.angle += st.vel * dt
        // 旋转按 20fps 节流；缩放（dirty）立即提交保证跟手，两者共用一次 relayout；
        // 上一次 relayout 尚未完成（busy）时跳帧排队，防止异步乱序覆盖
        if (!st.busy && (st.dirty || (st.n = (st.n + 1) % 3) === 0)) {
          st.dirty = false
          st.busy = true
          // Plotly 4.x relayout 嵌套对象写法 {'scene.camera.eye': {...}} 静默无效，
          // 点路径逐分量写入是实测有效的官方路径
          Plotly.relayout(st.el, {
            'scene.camera.eye.x': st.radius * Math.cos(st.angle),
            'scene.camera.eye.y': st.radius * Math.sin(st.angle),
            'scene.camera.eye.z': st.z,
          } as any).catch(() => {}).finally(() => { st.busy = false })
        }
      }
    }
    st.raf = requestAnimationFrame(tick)
  }
  st.raf = requestAnimationFrame(tick)
  spins.push(st)
}

// 3x3 邻域平滑：稀疏的任务计数变成连续曲面
function smooth(m: number[][], times = 2) {
  for (let t = 0; t < times; t++) {
    const src = m.map(r => [...r])
    m = m.map((row, y) => row.map((_, x) => {
      let s = 0
      for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++)
        s += src[(y + dy + 7) % 7][(x + dx + 24) % 24]
      return s / 9
    }))
  }
  return m
}

function initTrend(s: Stats) {
  if (!trendEl.value) return
  const el = trendEl.value
  const days = s.daily.map(d => d.date.slice(5))
  const tasks = s.daily.map(d => d.count)
  const events = s.event_daily.map(d => d.count)
  const tickIdx = [0, 7, 14, 21, 29]
  Plotly.newPlot(el, [
    {type: 'scatter3d', mode: 'lines', name: '任务量',
      x: tasks.map((_, i) => i), y: tasks.map(() => 0), z: tasks,
      line: {color: '#6b9ab5', width: 8},
      customdata: days,
      hovertemplate: '<b>任务量</b><br>日期：%{customdata}<br>数量：%{z} 件<br><extra>滚轮缩放 · 双击复位</extra>'},
    {type: 'scatter3d', mode: 'lines', name: '事件量',
      x: events.map((_, i) => i), y: events.map(() => 1), z: events,
      line: {color: '#9c8ec9', width: 8},
      customdata: days,
      hovertemplate: '<b>事件量</b><br>日期：%{customdata}<br>数量：%{z} 件<br><extra>滚轮缩放 · 双击复位</extra>'},
  ] as any, {
    ...baseLayout(),
    scene: {
      xaxis: axis('日期（近30天）', {range: [-1, 30], tickvals: tickIdx, ticktext: tickIdx.map(i => days[i] ?? '')}),
      yaxis: axis('指标轨道', {range: [-0.6, 1.6], tickvals: [0, 1], ticktext: ['任务量', '事件量']}),
      zaxis: axis('数量（件）', {range: [0, Math.max(...events, 1) * 1.15]}),
      camera: {eye: {x: 1.7, y: -1.45, z: 0.75}},
      aspectmode: 'cube',
    },
  } as any, CONFIG).then(() => registerSpin('trend', el))
  bindClick('trend', el, pt => `${pt.data.name} · ${days[pt.x] ?? ''} · ${pt.z} 件`)
  charts.push(el)
}

function initScatter(s: Stats) {
  if (!scatterEl.value) return
  const el = scatterEl.value
  const dateLabel = (i: number) => s.daily[i]?.date.slice(5) ?? ''
  const present = ['completed', 'running', 'queued', 'failed']
      .filter(st => s.task_points.some(p => p.s === st))
  const traces = present.map(st => {
    const pts = s.task_points.filter(p => p.s === st)
    return {
      type: 'scatter3d', mode: 'markers', name: STATUS_NAME[st],
      x: pts.map(p => p.d), y: pts.map(p => p.h), z: pts.map(p => p.z),
      marker: {size: pts.map(p => 4 + p.z * 1.4), color: STATUS_COLOR[st], opacity: 0.88},
      customdata: pts.map(p => [dateLabel(p.d)]),
      hovertemplate: '<b>%{fullData.name}</b><br>日期：%{customdata[0]}<br>提交小时：%{y} 时<br>当日第 %{z} 个任务<extra>图例可点击显隐</extra>',
    }
  })
  Plotly.newPlot(el, traces as any, {
    ...baseLayout(),
    scene: {
      xaxis: axis('日期序号（近30天）', {range: [-1, 30], tickvals: [0, 7, 14, 21, 29]}),
      yaxis: axis('提交小时（0-23时）', {range: [-1, 24], tickvals: [0, 6, 12, 18, 23]}),
      zaxis: axis('当日任务序号', {range: [0, Math.max(...s.task_points.map(p => p.z), 1) * 1.15]}),
      camera: {eye: {x: 1.55, y: -1.55, z: 0.85}},
      aspectmode: 'cube',
    },
  } as any, CONFIG).then(() => registerSpin('scatter', el))
  bindClick('scatter', el, pt => `${pt.data.name} · ${dateLabel(pt.x)} ${pt.y} 时 · 当日第 ${pt.z} 个`)
  charts.push(el)
}

function initSurface(s: Stats) {
  if (!surfaceEl.value) return
  const el = surfaceEl.value
  const m = smooth(s.task_matrix.map(r => [...r]))
  const zmax = Math.max(...m.flat(), 1)
  Plotly.newPlot(el, [{
    type: 'surface', name: '任务密度曲面', showlegend: false,
    x: Array.from({length: 24}, (_, i) => i),
    y: WEEK,
    z: m,
    colorscale: [[0, '#0b1f38'], [0.35, '#25476e'], [0.65, '#3f6f9e'], [0.85, '#6b9ab5'], [1, '#9dbdd4']],
    zmin: 0, zmax,
    colorbar: {title: {text: '任务密度', side: 'top', font: {size: 10, color: '#7fa8cc'}},
      tickfont: {size: 9, color: '#7fa8cc'}, thickness: 10, len: 0.5, outlinewidth: 0},
    contours: {z: {show: true, usecolormap: true, highlightcolor: '#9dbdd4', project: {z: true}}},
    hovertemplate: '<b>%{y}</b><br>提交小时：%{x} 时<br>任务量：%{z:.2f} 件<br><extra>滚轮缩放 · 拖拽旋转</extra>',
  } as any], {
    ...baseLayout(),
    showlegend: false,
    scene: {
      xaxis: axis('提交小时（0-23时）', {range: [-0.5, 23.5], tickvals: [0, 4, 8, 12, 16, 20],
        ticktext: ['0时', '4时', '8时', '12时', '16时', '20时']}),
      yaxis: axis('星期'),
      zaxis: axis('任务量（件）', {range: [0, zmax * 1.15]}),
      camera: {eye: {x: 1.5, y: -1.7, z: 0.9}},
      aspectmode: 'cube',
    },
  } as any, CONFIG).then(() => registerSpin('surface', el))
  bindClick('surface', el, pt => `${pt.y} ${pt.x} 时 · 任务量 ${(pt.z as number).toFixed(2)} 件`)
  charts.push(el)
}

const resize = () => charts.forEach(el => Plotly.Plots.resize(el))

onMounted(async () => {
  oriMq = window.matchMedia('(orientation: portrait)')
  oriMq.addEventListener('change', onOrientation)
  onOrientation()
  clockTimer = window.setInterval(() =>
      clock.value = new Date().toLocaleString('zh-CN', {hour12: false}), 1000)
  clock.value = new Date().toLocaleString('zh-CN', {hour12: false})
  try {
    stats.value = await statsData()
  } catch {
    stats.value = null
  }
  // URL 加 ?demo 可强制预览演示数据；后端无任务或接口不可用时也自动回退演示数据。
  const isEmpty = new URLSearchParams(location.search).has('demo')
      || !stats.value || stats.value.totals.tasks === 0
  const data: Stats = isEmpty ? mockStats : stats.value!
  demo.value = isEmpty
  stats.value = data
  initScatter(data)
  initSurface(data)
  initTrend(data)
  window.addEventListener('resize', resize)
})

onBeforeUnmount(() => {
  spins.forEach(s => cancelAnimationFrame(s.raf))
  oriMq?.removeEventListener('change', onOrientation)
  window.removeEventListener('resize', resize)
  clearInterval(clockTimer)
  charts.forEach(el => Plotly.purge(el))
  charts = []
})
</script>
<template>
  <section class="dash">
    <div class="dash-head">
      <div>
        <span class="dash-eyebrow">AI OFFICE · DATA SCREEN</span>
        <h2>智能办公可视化大屏<span v-if="demo" class="demo-badge">演示数据</span></h2>
      </div>
      <div class="spin-ctrl">
        <button class="spin-btn" :class="{on: !spinOn}" @click="spinOn = !spinOn; applySpin()">
          {{ spinOn ? '⏸ 暂停旋转' : '▶ 开启旋转' }}
        </button>
        <button class="spin-btn" @click="spinSpeed = SPIN_STEPS[(SPIN_STEPS.indexOf(spinSpeed) + 1) % SPIN_STEPS.length]; applySpin()">
          速度 {{ spinSpeed }}×
        </button>
        <div class="dash-clock">{{ clock }}</div>
      </div>
    </div>
    <div v-if="portrait && !tipDismissed" class="ori-tip">
      <span>当前为竖屏 —— 旋转设备可获得最佳大屏体验。</span>
      <button class="lock" @click="fullscreenLandscape">全屏并锁定横屏</button>
      <button class="ghost" @click="tipDismissed = true">知道了</button>
    </div>
    <div class="stat-row">
      <div v-for="c in cards" :key="c.label" class="stat-card" :style="{'--c': c.color}">
        <b>{{ c.value }}</b><small>{{ c.label }}</small>
      </div>
    </div>
    <div class="chart-grid">
      <div class="chart-card">
        <div class="chart-head"><Activity :size="15"/> 任务执行轨迹 · 三维散点</div>
        <div ref="scatterEl" class="chart"/>
        <p v-if="sel.scatter" class="sel-line">已选中：{{ sel.scatter }}</p>
        <div class="axis-bar">
          <span><b>X</b>日期（近30天，左旧右新）</span>
          <span><b>Y</b>提交小时（0-23时）</span>
          <span><b>Z</b>当日任务序号</span>
          <span class="wide">点色 = 执行状态 · 点径 = 当日累计量</span>
        </div>
      </div>
      <div class="chart-card">
        <div class="chart-head"><Waves :size="15"/> 任务活跃度曲面 · 星期 × 小时</div>
        <div ref="surfaceEl" class="chart"/>
        <p v-if="sel.surface" class="sel-line">已选中：{{ sel.surface }}</p>
        <div class="axis-bar">
          <span><b>X</b>提交小时（0-23时）</span>
          <span><b>Y</b>星期（周一至周日）</span>
          <span><b>Z</b>任务数量（件）</span>
          <span class="wide">曲面颜色 = 任务密度，右上角渐变条为图例</span>
        </div>
      </div>
      <div class="chart-card">
        <div class="chart-head"><TrendingUp :size="15"/> 近30天趋势 · 3D 双曲线</div>
        <div ref="trendEl" class="chart"/>
        <p v-if="sel.trend" class="sel-line">已选中：{{ sel.trend }}</p>
        <div class="axis-bar">
          <span><b>X</b>日期（近30天）</span>
          <span><b>Y</b>指标轨道（任务量 / 事件量）</span>
          <span><b>Z</b>数量（件）</span>
          <span class="wide">曲线颜色对应右上角图例</span>
        </div>
      </div>
    </div>
    <div v-if="stats?.files.types.length" class="type-row">
      <span v-for="(t, i) in stats.files.types" :key="t.name" class="type-chip"
            :style="{'--c': CHIP_COLORS[i % CHIP_COLORS.length]}">{{ t.name.toUpperCase() }}<b>{{ t.count }}</b></span>
    </div>
    <p v-if="demo" class="dash-empty">当前展示的是演示数据 —— 提交真实任务后，大屏会自动切换为实时统计。</p>
  </section>
</template>
<style scoped>
.dash{background:radial-gradient(900px 320px at 72% -8%, #0e2c5599, transparent 70%),linear-gradient(180deg,#060d1f,#04080f);min-height:calc(100vh - 65px);padding:30px 36px;color:#cfe3f7}
.dash-head{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:24px}
.dash-eyebrow{font-size:10px;letter-spacing:2.4px;color:#7fa7c9;font-weight:700}
.dash-head h2{margin:9px 0 0;font-size:26px;color:#eaf4ff;letter-spacing:1px}
.dash-clock{font-size:13px;color:#7fa8cc;font-variant-numeric:tabular-nums;border:1px solid #16314f;padding:9px 15px;border-radius:9px;background:#0a1526}
.spin-ctrl{display:flex;gap:10px;align-items:center}
.spin-btn{border:1px solid #1c3a5f;background:#0a1526;color:#7fa8cc;font-size:12px;padding:8px 14px;border-radius:9px;cursor:pointer;transition:all .2s}
.spin-btn:hover{border-color:#4a6f96;color:#9cc3dd}
.spin-btn.on{border-color:#d0ab5e;color:#d0ab5e}
.ori-tip{display:flex;align-items:center;gap:12px;margin-bottom:16px;padding:11px 16px;font-size:11px;color:#d0ab5e;background:#d0ab5e14;border:1px solid #d0ab5e3d;border-radius:10px}
.ori-tip span{flex:1}
.ori-tip button{border:0;border-radius:8px;padding:7px 14px;font-size:11px;cursor:pointer}
.ori-tip .lock{background:#6e5a24;color:#e6d191;font-weight:600}
.ori-tip .ghost{background:none;border:1px solid #d0ab5e3d;color:#d0ab5e}
.stat-row{display:grid;grid-template-columns:repeat(6,1fr);gap:12px;margin-bottom:16px}
.stat-card{background:#0a1526;border:1px solid #16314f;border-radius:12px;padding:15px 17px;position:relative;overflow:hidden}
.stat-card::after{content:'';position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--c)}
.stat-card b{display:block;font-size:23px;color:var(--c);font-variant-numeric:tabular-nums;margin-bottom:4px}
.stat-card small{font-size:10px;color:#6d8db0;letter-spacing:1.4px}
.chart-grid{display:grid;grid-template-columns:1fr 1.35fr 1fr;gap:14px}
.chart-card{background:#0a1526;border:1px solid #16314f;border-radius:14px;overflow:hidden;box-shadow:0 0 30px #0a2a4a55;transition:border-color .25s,box-shadow .25s}
.chart-card:hover{border-color:#26507e;box-shadow:0 0 44px #0f346a80}
.chart-head{height:44px;display:flex;align-items:center;gap:8px;padding:0 16px;font-size:11px;color:#8fb3d6;border-bottom:1px solid #122a45}
.chart-head svg{width:15px;color:#7fa7c9}
.chart{height:430px}
.sel-line{margin:0;padding:7px 15px;font-size:10px;color:#9cc3dd;background:#0d2438;border-top:1px solid #122a45}
.chart .modebar{background:rgba(10,21,38,.75)!important;border-radius:8px}
.axis-bar{display:flex;flex-wrap:wrap;gap:4px 14px;padding:8px 15px;font-size:10px;color:#6d8db0;border-top:1px solid #122a45;background:#081323}
.axis-bar b{color:#7fa7c9;font-weight:700;margin-right:4px}
.axis-bar .wide{flex-basis:100%;color:#527aa3}
.axis-bar span{white-space:nowrap}
.type-row{display:flex;flex-wrap:wrap;gap:9px;margin-top:15px}
.type-chip{display:flex;align-items:center;gap:8px;font-size:11px;letter-spacing:1px;color:#bcd6ee;background:#0d1f38;border:1px solid #1c3a5f;border-radius:20px;padding:7px 13px;box-shadow:inset 0 0 12px #6b9ab514}
.type-chip b{color:var(--c);font-variant-numeric:tabular-nums}
.type-chip::before{content:'';width:7px;height:7px;border-radius:50%;background:var(--c);box-shadow:0 0 8px var(--c)}
.demo-badge{display:inline-block;vertical-align:middle;margin-left:12px;font-size:10px;font-weight:700;letter-spacing:2px;color:#d0ab5e;border:1px solid #d0ab5e55;background:#d0ab5e14;border-radius:14px;padding:4px 11px}
.dash-empty{margin-top:16px;font-size:11px;color:#6d8db0}
@media(max-width:1250px){.chart-grid{grid-template-columns:1fr}.stat-row{grid-template-columns:repeat(3,1fr)}}
</style>
