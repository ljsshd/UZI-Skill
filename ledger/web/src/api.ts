// 只读台账 API 客户端。
// 金额/分数均为后端返回的十进制字符串，前端只做字符串展示，禁止 Number()/parseFloat 运算。

export const API_PATHS = {
  dashboard: '/api/v1/dashboard',
  candidates: '/api/v1/candidates',
  positions: '/api/v1/positions',
  gaps: '/api/v1/gaps',
  audits: '/api/v1/audits',
} as const

export type ApiErrorKind = 'unauthorized' | 'unavailable' | 'network' | 'http'

export class ApiError extends Error {
  readonly kind: ApiErrorKind
  readonly code: string
  readonly status: number

  constructor(kind: ApiErrorKind, message: string, code = '', status = 0) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.code = code
    this.status = status
  }
}

export type Row = Record<string, unknown>

interface ErrorBody {
  code: string
  message: string
}

async function parseErrorBody(resp: Response): Promise<ErrorBody> {
  let code = ''
  let message = ''
  try {
    const raw = await resp.text()
    if (raw) {
      const data = JSON.parse(raw) as unknown
      if (data && typeof data === 'object') {
        const obj = data as Record<string, unknown>
        if (typeof obj.error === 'string') code = obj.error
        if (typeof obj.message === 'string') message = obj.message
      }
    }
  } catch {
    // 非 JSON 错误响应，忽略响应体解析失败
  }
  return { code, message }
}

export async function apiGet(path: string, token: string): Promise<unknown> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`

  let resp: Response
  try {
    resp = await fetch(path, { method: 'GET', headers, cache: 'no-store' })
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err)
    throw new ApiError('network', detail || '网络请求失败', 'network_error')
  }

  if (!resp.ok) {
    const { code, message } = await parseErrorBody(resp)
    if (resp.status === 401) {
      throw new ApiError('unauthorized', message || '401 未授权', code || 'unauthorized', 401)
    }
    if (resp.status === 503) {
      throw new ApiError(
        'unavailable',
        message || '数据库未配置或不可用',
        code || 'database_unavailable',
        503,
      )
    }
    const detail = message ? `：${message}` : ''
    throw new ApiError(
      'http',
      `HTTP ${resp.status}${code ? ' ' + code : ''}${detail}`,
      code,
      resp.status,
    )
  }

  try {
    const raw = await resp.text()
    if (!raw) return null
    return JSON.parse(raw) as unknown
  } catch {
    throw new ApiError('http', '响应不是合法 JSON', 'invalid_json', resp.status)
  }
}

// 列表接口兼容裸数组或 {candidates:[...]} / {positions:[...]} 等包裹形态。
export function extractList(payload: unknown, keys: string[]): Row[] {
  let raw: unknown[] = []
  if (Array.isArray(payload)) {
    raw = payload
  } else if (payload && typeof payload === 'object') {
    const obj = payload as Record<string, unknown>
    for (const key of [...keys, 'items', 'data']) {
      const candidate = obj[key]
      if (Array.isArray(candidate)) {
        raw = candidate
        break
      }
    }
  }
  return raw.map((item): Row => {
    if (item && typeof item === 'object' && !Array.isArray(item)) {
      return item as Row
    }
    return { value: item }
  })
}

export function isMissing(value: unknown): boolean {
  if (value === null || value === undefined) return true
  if (typeof value === 'string') return value.trim() === ''
  return false
}

// 仅做字符串展示格式化；不对金额/分数做数值转换或运算。
export function text(value: unknown): string {
  if (isMissing(value)) return '—'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return '—'
    }
  }
  return String(value)
}
