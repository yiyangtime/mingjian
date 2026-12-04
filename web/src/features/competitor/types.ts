/** 竞品追踪页的本地契约：后端响应与页面行结构；跨域共享类型放 shared/types.ts。 */

export type Stage = 1 | 2 | 3
export type Tab = 'report' | 'diff' | 'src'

/** 步骤条的一行：同名步骤可能重复出现，key 由 idx+name 合成 */
export interface StepRow {
  key: string
  name: string
  status: string
  detail: string
}

export interface LogLine {
  ts: string
  msg: string
  level: string
}

export interface Monitor {
  name: string
  code?: string
  market?: string
  credit_code?: string
  type_label?: string
  industry?: string
  business?: string
  full_name?: string
  website?: string
  /** 旧存档没有官网时补拉过一次，避免每次进页都重复请求 */
  site_tried?: boolean
  enriched?: boolean
}

export interface ProfileResp {
  name: string
  full_name: string
  code: string
  market: string
  type_label: string
  listed: boolean
  industry: string
  main_business: string
  region: string
  credit_code?: string
  reg_status?: string
  reg_capital?: string
  establish_date?: string
  website?: string
  source: string
}

export interface SearchItem {
  name: string
  code?: string
  market?: string
  column?: string
  delisted?: boolean
  /** listed=证券主体；registry=工商登记；local=本地档案；news=资讯线索；manual=按输入名称建档 */
  source?: 'listed' | 'registry' | 'local' | 'news' | 'manual'
  hint?: string
  credit_code?: string
  reg_status?: string
  reg_capital?: string
  establish_date?: string
  website?: string
}

export interface Candidate {
  name: string
  listed?: boolean
  code?: string
  count?: number
  evidence?: { quote?: string; url?: string; date?: string; source?: string }
}

export interface DiscoverResp {
  candidates?: Candidate[]
  queries?: string[]
  scanned?: number
  fetched?: number
  notes?: string[]
}

export interface Coverage {
  filled: number
  total: number
  blank?: [string, string][]
}

/** 监控页的一次检查结果：正文摘要与差异摘要只保留片段，不存整页。 */
export interface WatchSnapshot {
  id?: number
  run_at: string
  changed: number
  note: string
  excerpt: string
  diff_excerpt: string
}

export interface WatchTarget {
  id: string
  entity_key: string
  company: string
  url: string
  selector: string
  interval_min: number
  keywords: string
  enabled: number
  next_run_at: string
  last_run_at: string
  last_status: string
  last_error: string
  created_at: string
  updated_at: string
  last?: WatchSnapshot | null
  changes?: number
}

export interface WatchResp {
  targets: WatchTarget[]
  running?: boolean
  limits?: { interval_min: number; interval_max: number; targets: number }
}

export interface WatchCheck {
  ok?: boolean
  check?: { status: string; note?: string; error?: string }
  target?: WatchTarget
}

export interface SubjectResp {
  found?: boolean
  subject?: Record<string, string>
  coverage?: Coverage
  error?: string
}