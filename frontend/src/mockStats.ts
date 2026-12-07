import type {Stats} from './api'

/**
 * 可视化大屏演示数据（固定种子伪随机，每次加载结果一致）。
 * 数据特征：工作时段双峰（10点/15点）、午休回落、周末低谷、
 * 月末冲刺峰值 + 假期谷值、温和递增趋势，含局部峰谷噪声。
 * 后端无真实数据时自动回退到这份模拟数据。
 */

function mulberry32(seed: number) {
  let s = seed
  return () => {
    s = (s + 0x6D2B79F5) | 0
    let t = Math.imul(s ^ (s >>> 15), 1 | s)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const rand = mulberry32(20261201)
const jitter = (amp: number) => (rand() - 0.5) * 2 * amp
const pad = (n: number) => String(n).padStart(2, '0')

// 工作时段权重曲线：24 小时，早 9 点起步、10 点与 15 点双峰、12-13 点午休回落、夜间趋零
const HOUR_CURVE = [0.04, 0.02, 0.01, 0.01, 0.02, 0.04, 0.08, 0.22, 0.55, 0.95, 1.3, 1.1,
  0.5, 0.7, 1.2, 1.45, 1.05, 0.75, 0.4, 0.25, 0.16, 0.1, 0.07, 0.05]
// 星期因子：周一最忙，周五收尾，周末低谷（周一=0）
const DAY_FACTOR = [1.18, 1.12, 1.04, 1.08, 0.92, 0.32, 0.26]

const DAYS = 30
const dates = Array.from({length: DAYS}, (_, i) => {
  const d = new Date(2026, 10, 2) // 2026-11-02 起，至 2026-12-01
  d.setDate(d.getDate() + i)
  return d
})
const dateStr = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`

// 近 30 天每日任务量：基础 4 单 × 递增趋势 × 周期波动 × 周末衰减 + 噪声
const daily = dates.map((d, i) => {
  const weekend = d.getDay() === 0 || d.getDay() === 6
  let v = 4 * (1 + i * 0.018) * (1 + 0.25 * Math.sin(i * 0.9)) * (weekend ? 0.3 : 1) + jitter(1.6)
  if (i === 22) v += 8      // 11-24 月末冲刺：局部峰值
  if (i === 11) v *= 0.4    // 11-13 假期：谷值
  return Math.max(0, Math.round(v))
})

// 近 30 天每日执行事件量：与任务量正相关、噪声更大
const event_daily = dates.map((d, i) => {
  const weekend = d.getDay() === 0 || d.getDay() === 6
  return Math.max(0, Math.round(daily[i] * 6 + jitter(5) + (weekend ? -4 : 0)))
})

// 星期 × 小时 任务量矩阵（7×24）
const task_matrix = Array.from({length: 7}, (_, w) =>
    HOUR_CURVE.map(c => Math.max(0, Math.round(c * DAY_FACTOR[w] * 6 + jitter(2.2)))))

// 星期 × 小时 事件量矩阵（7×24）
const event_matrix = Array.from({length: 7}, (_, w) =>
    HOUR_CURVE.map(c => Math.max(0, Math.round(c * DAY_FACTOR[w] * 14 + jitter(4)))))

// 每个任务一个三维散点：d=日期序号、h=小时、z=当日序号、s=状态
const STATUS_POOL: [string, number][] = [['completed', 0.82], ['running', 0.06], ['queued', 0.05], ['failed', 0.07]]
function pickStatus() {
  let r = rand()
  for (const [s, p] of STATUS_POOL) {
    if (r < p) return s
    r -= p
  }
  return 'completed'
}
function pickHour(w: number) {
  const weights = HOUR_CURVE.map(c => c * DAY_FACTOR[w])
  let r = rand() * weights.reduce((a, b) => a + b, 0)
  for (let h = 0; h < 24; h++) {
    r -= weights[h]
    if (r <= 0) return h
  }
  return 10
}
const task_points: Stats['task_points'] = []
dates.forEach((d, i) => {
  const w = (d.getDay() + 6) % 7
  for (let k = 1; k <= daily[i]; k++)
    task_points.push({d: i, h: pickHour(w), z: k, s: pickStatus()})
})

const countBy = (s: string) => task_points.filter(p => p.s === s).length
const tasks = task_points.length
const events = event_daily.reduce((a, b) => a + b, 0)
const completed = countBy('completed')
const failed = countBy('failed')
const running = countBy('running') + countBy('queued')

// 成果文件类型分布（带合理体积差异）
const FILE_TYPES: [string, number, number][] = [ // [类型, 数量, 平均字节]
  ['docx', 14, 331_000], ['xlsx', 9, 182_000], ['pptx', 6, 1_240_000],
  ['pdf', 5, 903_000], ['csv', 4, 58_000], ['md', 3, 9_000], ['txt', 2, 6_000],
]

export const mockStats: Stats = {
  totals: {
    tasks,
    completed,
    running,
    failed,
    events,
    completion_rate: Math.round(completed / tasks * 1000) / 10,
  },
  daily: dates.map((d, i) => ({date: dateStr(d), count: daily[i]})),
  event_daily: dates.map((d, i) => ({date: dateStr(d), count: event_daily[i]})),
  task_points,
  task_matrix,
  event_matrix,
  modes: {demo: 38, deepagents: tasks - 38},
  event_types: {
    queued: tasks, started: tasks, plan: 71, tool: 95, artifact: 58,
    validation: tasks, completed, warning: 9, error: failed,
  },
  files: {
    count: FILE_TYPES.reduce((a, [, n]) => a + n, 0),
    total_size: FILE_TYPES.reduce((a, [, n, size]) => a + n * size, 0),
    types: FILE_TYPES.map(([name, count]) => ({name, count})),
  },
}
