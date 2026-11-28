// Типы ответов API этапа 2 (см. prototype/README.md) и обёртка над $fetch с адресом бэкенда из runtime config

export interface Factor {
  kind: 'base' | 'negative' | 'repeat' | 'sla_breach' | 'escalation' | 'on_time' | 'csat'
  delta: number
  text: string
  ts: string
  request_id?: number
}

export interface Stay {
  id: number
  room: string
  guest_name: string
  check_in: string
  check_out: string
  stage: string
  gji: number
  open_alerts: number
  synthetic: number // 1 — путь сгенерирован симулятором (app/simulate.py)
}

export interface Message {
  id: number
  role: 'user' | 'assistant'
  text: string
  ts: string
  stage: string | null
  intent: string | null
  sentiment: number | null
  department: string | null
  tool_calls?: ToolCall[]
}

export interface Request {
  id: number
  stay_id: number | null
  room: string
  type: string
  details: string
  urgency: string
  department: string
  status: 'new' | 'in_progress' | 'done' | 'cancelled'
  created_at: string
  sla_minutes: number
  closed_at: string | null
  csat: number | null
  overdue?: boolean
}

export interface Alert {
  id: number
  stay_id: number
  reason: string
  gji: number
  created_at: string
  ack: boolean
  acked_at: string | null
  room?: string
  guest_name?: string
}

export interface StayEvent {
  id: number
  type: 'message' | 'request_created' | 'request_closed' | 'sla_breach' | 'csat' | 'escalation' | 'alert'
  ts: string
  data: Record<string, any>
}

export interface StayDetail extends Omit<Stay, 'open_alerts'> {
  factors: Factor[]
  events: StayEvent[]
  messages: Message[]
  requests: Request[]
  alerts: Alert[]
  has_case: boolean
}

export interface TrainingCase {
  stay_id: number
  created_at: string
  title: string
  situation: string
  problem: string
  scenario: string[]
  questions: string[]
}

export interface ToolCall {
  name: string
  arguments: Record<string, any>
  result: Record<string, any>
}

export interface Heatmap {
  stages: string[]
  departments: string[]
  cells: { stage: string; department: string; count: number; negative_share: number }[]
}

export interface SlaRow {
  department: string
  total: number
  closed: number
  avg_close_minutes: number | null
  breach_share: number
  avg_csat: number | null
}

export function useApi() {
  const baseURL = useRuntimeConfig().public.apiBase as string
  return <T>(path: string, opts: { method?: 'GET' | 'POST'; body?: object; query?: Record<string, string> } = {}) =>
    $fetch<T>(path, { baseURL, ...opts })
}

export const gjiClass = (score: number) => (score >= 70 ? 'gji-good' : score >= 50 ? 'gji-warn' : 'gji-bad')

export const hhmm = (ts?: string | null) => (ts ? ts.slice(11, 16) : '')

export const STATUS: Record<string, string> = {
  new: 'новая', in_progress: 'в работе', done: 'выполнена', cancelled: 'отменена',
}
