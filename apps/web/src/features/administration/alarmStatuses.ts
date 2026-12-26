import type { AlarmStatus } from '../../shared/api/records'

export const alarmStatuses: Record<AlarmStatus, string> = {
  pending: '待处理',
  resolved: '已解决',
  ignored: '已忽略'
}
