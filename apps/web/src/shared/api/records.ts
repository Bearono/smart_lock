export interface GuestPass {
  id: number
  guest_name: string | null
  device_id: string
  is_active: boolean
  valid_until: string
  used_count: number
  max_uses: number
}
export interface GuestCreation {
  pass_code: string
  valid_until: string
}
export interface Member {
  id: number
  username: string
  role: string
  status: string
  created_at: string
}
export interface Activity {
  id: number
  timestamp: string
  username?: string
  action?: string
  device_id?: string
  command_id?: string
  expected_username?: string
  face_user_id?: string
  passed?: boolean
  request_id?: string
  similarity_score?: number
  liveness_score?: number | null
  failure_reason?: string
  snapshot?: string | null
}
export type AlarmStatus = 'pending' | 'resolved' | 'ignored'
export interface AlarmTransition {
  event: 'status' | 'acknowledge'
  revision: number
  from_status: AlarmStatus
  to_status: AlarmStatus
  actor: string
  changed_at: string
  note: string | null
}
export interface AlarmHistory {
  items: AlarmTransition[]
  next_before: number | null
}
export interface Alarm {
  id: number
  device_id: string | null
  revision: number
  time: string
  type: string
  status: AlarmStatus
  message: string
  acknowledged_by: string | null
  acknowledged_at: string | null
  handled_by: string | null
  handled_at: string | null
  email_status: string
  email_attempts: number | null
  email_max_attempts: number | null
  email_retry_at: string | null
  snapshot?: string | null
}
export interface Operations {
  observation_timestamp_seconds: number
  devices_online: number
  devices_offline: number
  devices_disabled: number
  devices_never_seen: number
  devices_clock_skew: number
  alarms_pending: number
  alarms_unacknowledged: number
  oldest_pending_alarm_age_seconds: number
  mail_ready: number
  mail_delayed: number
  mail_sending: number
  mail_abandoned: number
  mail_failed: number
  commands_pending: number
  commands_overdue: number
  receipts_5m: number
  receipt_errors_5m: number
  max_receipt_delay_5m_seconds: number
  media_assets: number
}

export interface Evidence {
  operations?: Operations
  verification_status:
    | 'passed'
    | 'failed'
    | 'running'
    | 'mismatch'
    | 'unidentified'
    | 'invalid'
    | 'missing'
  observed_at: string
  protocol: { version: string; handshake: string; envelope: string; legacy_upload_enabled: boolean }
  controls: Array<{ name: string; detail: string }>
  storage: { sessions: number; receipts: number; commands: number }
  limitations: string[]
  verification: {
    passed: boolean
    created_at: string
    environment: string
    git_sha: string
    source_digest: string
    scope: string
    checks: Array<{ name: string; exit_code: number }>
  } | null
}
