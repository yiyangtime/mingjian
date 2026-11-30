/** 运行治理页的本地契约：服务状态、审计日志与省站健康，仅本功能域使用。 */

export interface SystemInfo {
  version: string
  server: string
  python: string
  platform: string
  uptime_sec: number
  now: string
  paths: { root: string; db: string; output: string; logs: string }
  db_backend: 'sqlite' | 'postgres' | 'mysql'
  db_bytes: number
  output: { reports: number; tables: number; files: number }
  counts: Record<string, number>
  llm: { active: boolean; model: string; base: string }
  scheduler: { running: boolean }
  limits: Record<string, number>
}

export interface AuditRow {
  id?: number
  ts?: string
  actor?: string
  action?: string
  target?: string
  entity_key?: string
  run_id?: string
  old_value?: string
  new_value?: string
  reason?: string
}

export interface ProvSite {
  province: string
  name: string
  /** true=可用，false=不可达，null=还没探测过 */
  available: boolean | null
  last_try: string
  last_ok: string
  fails: number
  reason: string
}

export interface ProvHealth {
  sites: ProvSite[]
  total: number
  probed: number
  ok: number
  bad: number
  untested: number
  checked_at: string
}