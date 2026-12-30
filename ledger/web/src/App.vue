<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { API_PATHS, ApiError, apiGet, extractList, isMissing, text } from './api'
import type { ApiErrorKind } from './api'

const TOKEN_KEY = 'ledger_api_token'

type Row = Record<string, unknown>
type Status = 'no-token' | 'loading' | 'ready' | 'empty' | 'error'

interface ListState {
  status: Status
  rows: Row[]
  errorKind: ApiErrorKind | ''
  errorText: string
}

interface DashboardState {
  status: Status
  asOf: string
  summary: { key: string; label: string; value: string }[]
  errorKind: ApiErrorKind | ''
  errorText: string
}

interface Column {
  key: string
  label: string
  wrap?: boolean
}

function emptyList(): ListState {
  return { status: 'no-token', rows: [], errorKind: '', errorText: '' }
}

function emptyDashboard(): DashboardState {
  return { status: 'no-token', asOf: '—', summary: [], errorKind: '', errorText: '' }
}

let initialToken = ''
try {
  initialToken = sessionStorage.getItem(TOKEN_KEY) ?? ''
} catch {
  initialToken = ''
}

const token = ref(initialToken)
const dateFilter = ref('')
const bandFilter = ref('')

const dashboard = reactive<DashboardState>(emptyDashboard())
const candidates = reactive<ListState>(emptyList())
const positions = reactive<ListState>(emptyList())
const gaps = reactive<ListState>(emptyList())
const audits = reactive<ListState>(emptyList())

const candidateColumns: Column[] = [
  { key: 'date', label: '日期' },
  { key: 'code', label: '代码' },
  { key: 'name', label: '名称' },
  { key: 'score', label: '分数' },
  { key: 'coverage', label: '覆盖度' },
  { key: 'band', label: '分组' },
  { key: 'buy_price', label: '买入价' },
  { key: 'stop', label: '止损' },
  { key: 'target', label: '目标价' },
]

const positionColumns: Column[] = [
  { key: 'code', label: '代码' },
  { key: 'name', label: '名称' },
  { key: 'opened_date', label: '入场日' },
  { key: 'expected_exit_date', label: '预计退出日' },
  { key: 'quantity', label: '股数' },
  { key: 'avg_cost', label: '成本价' },
  { key: 'status', label: '状态' },
  { key: 'entry_id', label: '入场ID' },
  { key: 'updated_at', label: '更新时间' },
]

const gapColumns: Column[] = [
  { key: 'code', label: '代码' },
  { key: 'entry_date', label: '入场日' },
  { key: 'expected_exit_date', label: '预计退出日' },
  { key: 'received_price_date', label: '收到价格日' },
  { key: 'reason', label: '原因', wrap: true },
  { key: 'status', label: '状态' },
  { key: 'created_at', label: '创建时间' },
]

const auditColumns: Column[] = [
  { key: 'id', label: 'ID' },
  { key: 'created_at', label: '时间' },
  { key: 'file_sha256', label: '文件SHA256', wrap: true },
  { key: 'calendar_id', label: '日历ID' },
  { key: 'report', label: '报告', wrap: true },
]

const summaryLabels: Record<string, string> = {
  as_of: '数据截至',
  total: '合计',
  candidates: '候选数',
  candidate_count: '候选数',
  positions: '持仓数',
  open_positions: '持仓数',
  gaps: '缺口数',
  open_gaps: '未解决缺口',
  audits: '审计数',
  events: '事件数',
  pending: '待处理',
  settled: '已结算',
  candidates_total: '候选总数',
  positions_total: '持仓总数',
  gaps_open: '未解决缺口',
  gaps_total: '缺口总数',
  unscored: '未评分',
}

function describeError(err: unknown): { kind: ApiErrorKind; text: string } {
  if (err instanceof ApiError) {
    if (err.kind === 'unauthorized') {
      return { kind: 'unauthorized', text: '401 未授权：Token 无效或未通过鉴权' }
    }
    if (err.kind === 'unavailable') {
      return {
        kind: 'unavailable',
        text: `503 数据库未配置或不可用${err.code ? '（' + err.code + '）' : ''}`,
      }
    }
    if (err.kind === 'network') {
      return { kind: 'network', text: '网络错误：无法连接 ledger 服务' }
    }
    return { kind: 'http', text: `请求失败：${err.message}` }
  }
  return { kind: 'http', text: err instanceof Error ? err.message : '未知错误' }
}

function applyError(state: ListState | DashboardState, err: unknown) {
  const d = describeError(err)
  state.status = 'error'
  state.errorKind = d.kind
  state.errorText = d.text
  if ('rows' in state) state.rows = []
  else state.summary = []
}

function markNoToken() {
  for (const state of [dashboard, candidates, positions, gaps, audits]) {
    state.status = 'no-token'
    state.errorKind = ''
    state.errorText = ''
  }
  dashboard.asOf = '—'
  dashboard.summary = []
  candidates.rows = []
  positions.rows = []
  gaps.rows = []
  audits.rows = []
}

async function loadDashboard() {
  dashboard.status = 'loading'
  dashboard.errorKind = ''
  dashboard.errorText = ''
  try {
    const payload = await apiGet(API_PATHS.dashboard, token.value.trim())
    const obj =
      payload && typeof payload === 'object' && !Array.isArray(payload)
        ? (payload as Record<string, unknown>)
        : {}
    dashboard.asOf = isMissing(obj.as_of) ? '—' : text(obj.as_of)
    const summaryRaw =
      obj.summary && typeof obj.summary === 'object' && !Array.isArray(obj.summary)
        ? (obj.summary as Record<string, unknown>)
        : {}
    const cards: { key: string; label: string; value: string }[] = Object.entries(
      summaryRaw,
    ).map(([key, value]) => ({ key, label: summaryLabels[key] ?? key, value: text(value) }))
    // 后端真实 DTO 为扁平字段（无 summary/as_of）
    for (const key of ['candidates_total', 'positions_total', 'gaps_open', 'gaps_total']) {
      if (!isMissing(obj[key])) {
        cards.push({ key, label: summaryLabels[key] ?? key, value: text(obj[key]) })
      }
    }
    const byBand = obj.candidates_by_band
    if (byBand && typeof byBand === 'object' && !Array.isArray(byBand)) {
      for (const [band, count] of Object.entries(byBand as Record<string, unknown>)) {
        cards.push({ key: 'band:' + band, label: '候选 ' + band, value: text(count) })
      }
    }
    if (Array.isArray(obj.recent_events)) {
      cards.push({ key: 'recent_events', label: '最近事件', value: text(obj.recent_events.length) })
    }
    const cal = obj.calendar
    if (cal && typeof cal === 'object' && !Array.isArray(cal)) {
      const c = cal as Record<string, unknown>
      cards.push({
        key: 'calendar',
        label: '交易日历',
        value: [c.id, c.version, text(c.coverage_start) + '~' + text(c.coverage_end), c.count]
          .filter((v) => !isMissing(v))
          .map((v) => text(v))
          .join(' '),
      })
    }
    dashboard.summary = cards
    if (isMissing(obj.as_of) && dashboard.summary.length === 0) {
      dashboard.status = 'empty'
    } else {
      dashboard.status = 'ready'
    }
  } catch (err) {
    applyError(dashboard, err)
  }
}

async function loadList(
  state: ListState,
  url: string,
  wrapperKeys: string[],
): Promise<void> {
  state.status = 'loading'
  state.errorKind = ''
  state.errorText = ''
  try {
    const payload = await apiGet(url, token.value.trim())
    const rows = extractList(payload, wrapperKeys)
    state.rows = rows
    state.status = rows.length === 0 ? 'empty' : 'ready'
  } catch (err) {
    applyError(state, err)
  }
}

let candidateSeq = 0

async function loadCandidates() {
  if (!token.value.trim()) return
  const seq = ++candidateSeq
  const params = new URLSearchParams()
  if (dateFilter.value) params.set('date', dateFilter.value)
  if (bandFilter.value) params.set('band', bandFilter.value)
  const qs = params.toString()
  const url = API_PATHS.candidates + (qs ? `?${qs}` : '')
  candidates.status = 'loading'
  candidates.errorKind = ''
  candidates.errorText = ''
  try {
    const payload = await apiGet(url, token.value.trim())
    if (seq !== candidateSeq) return
    const rows = extractList(payload, ['candidates'])
    candidates.rows = rows
    candidates.status = rows.length === 0 ? 'empty' : 'ready'
  } catch (err) {
    if (seq !== candidateSeq) return
    applyError(candidates, err)
  }
}

async function refresh() {
  const t = token.value.trim()
  if (!t) {
    markNoToken()
    return
  }
  await Promise.allSettled([
    loadDashboard(),
    loadCandidates(),
    loadList(positions, API_PATHS.positions, ['positions']),
    loadList(gaps, API_PATHS.gaps, ['gaps']),
    loadList(audits, API_PATHS.audits, ['audits']),
  ])
}

function clearToken() {
  token.value = ''
  try {
    sessionStorage.removeItem(TOKEN_KEY)
  } catch {
    // ignore storage errors
  }
  markNoToken()
}

watch(token, (value) => {
  try {
    if (value) sessionStorage.setItem(TOKEN_KEY, value)
    else sessionStorage.removeItem(TOKEN_KEY)
  } catch {
    // ignore storage errors
  }
})

watch([dateFilter, bandFilter], () => {
  if (token.value.trim()) void loadCandidates()
})

onMounted(() => {
  if (token.value.trim()) void refresh()
})

function cell(row: Row, key: string): string {
  return text(row[key])
}

function rowKey(row: Row, index: number, prefix: string): string {
  const id = row.id ?? row.code ?? row.date
  return `${prefix}-${isMissing(id) ? 'row' : String(id)}-${index}`
}
</script>

<template>
  <header class="topbar">
    <h1>Ledger 只读看板</h1>
    <div class="grow">
      <input
        v-model="token"
        class="token-input mono"
        type="password"
        autocomplete="off"
        placeholder="API Token（仅保存在 sessionStorage）"
        aria-label="API Token"
        @keyup.enter="refresh"
      />
      <button type="button" @click="refresh">刷新</button>
      <button type="button" @click="clearToken">清除 Token</button>
    </div>
  </header>

  <section class="card">
    <h2>汇总</h2>
    <div v-if="dashboard.status === 'no-token'" class="state warn">
      未填写 Token：请在上方输入 API Token 后点击“刷新”。
    </div>
    <div v-else-if="dashboard.status === 'loading'" class="state">加载中…</div>
    <div v-else-if="dashboard.status === 'error'" class="state error">
      {{ dashboard.errorText }}
    </div>
    <div v-else-if="dashboard.status === 'empty'" class="state">暂无汇总数据。</div>
    <div v-else class="summary-grid">
      <div class="summary-item">
        <div class="summary-key">数据截至（as_of）</div>
        <div class="summary-value mono">{{ dashboard.asOf }}</div>
      </div>
      <div
        v-for="item in dashboard.summary"
        :key="item.key"
        class="summary-item"
        :title="item.key"
      >
        <div class="summary-key">{{ item.label }}</div>
        <div class="summary-value mono">{{ item.value }}</div>
      </div>
    </div>
  </section>

  <section class="card">
    <h2>候选</h2>
    <div class="filters">
      <label>
        日期
        <input v-model="dateFilter" type="date" aria-label="候选日期筛选" />
      </label>
      <label>
        分组
        <select v-model="bandFilter" aria-label="候选分组筛选">
          <option value="">全部</option>
          <option value=">65">&gt;65</option>
          <option value="60-65">60-65</option>
          <option value="<60">&lt;60</option>
          <option value="unscored">unscored</option>
        </select>
      </label>
    </div>
    <div v-if="candidates.status === 'no-token'" class="state warn">
      未填写 Token，无法加载候选。
    </div>
    <div v-else-if="candidates.status === 'loading'" class="state">加载中…</div>
    <div v-else-if="candidates.status === 'error'" class="state error">
      {{ candidates.errorText }}
    </div>
    <div v-else-if="candidates.status === 'empty'" class="state">
      当前筛选条件下暂无候选记录。
    </div>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th v-for="col in candidateColumns" :key="col.key">{{ col.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, idx) in candidates.rows" :key="rowKey(row, idx, 'candidate')">
            <td
              v-for="col in candidateColumns"
              :key="col.key"
              :class="{ mono: col.key !== 'name' }"
            >
              {{ cell(row, col.key) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>持仓</h2>
    <div v-if="positions.status === 'no-token'" class="state warn">
      未填写 Token，无法加载持仓。
    </div>
    <div v-else-if="positions.status === 'loading'" class="state">加载中…</div>
    <div v-else-if="positions.status === 'error'" class="state error">
      {{ positions.errorText }}
    </div>
    <div v-else-if="positions.status === 'empty'" class="state">暂无持仓记录。</div>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th v-for="col in positionColumns" :key="col.key">{{ col.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, idx) in positions.rows" :key="rowKey(row, idx, 'position')">
            <td v-for="col in positionColumns" :key="col.key" class="mono">
              {{ cell(row, col.key) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>结算缺口</h2>
    <div v-if="gaps.status === 'no-token'" class="state warn">
      未填写 Token，无法加载缺口。
    </div>
    <div v-else-if="gaps.status === 'loading'" class="state">加载中…</div>
    <div v-else-if="gaps.status === 'error'" class="state error">
      {{ gaps.errorText }}
    </div>
    <div v-else-if="gaps.status === 'empty'" class="state">暂无结算缺口。</div>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th v-for="col in gapColumns" :key="col.key">{{ col.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, idx) in gaps.rows" :key="rowKey(row, idx, 'gap')">
            <td v-for="col in gapColumns" :key="col.key" :class="{ mono: true, wrap: col.wrap }">
              {{ cell(row, col.key) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>审计</h2>
    <div v-if="audits.status === 'no-token'" class="state warn">
      未填写 Token，无法加载审计记录。
    </div>
    <div v-else-if="audits.status === 'loading'" class="state">加载中…</div>
    <div v-else-if="audits.status === 'error'" class="state error">
      {{ audits.errorText }}
    </div>
    <div v-else-if="audits.status === 'empty'" class="state">暂无审计记录。</div>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th v-for="col in auditColumns" :key="col.key">{{ col.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, idx) in audits.rows" :key="rowKey(row, idx, 'audit')">
            <td v-for="col in auditColumns" :key="col.key" :class="{ mono: true, wrap: col.wrap }">
              {{ cell(row, col.key) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
