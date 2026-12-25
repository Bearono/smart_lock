import type { DoorGrant, Entry } from '../api/portal'
import { historicalReceipt } from './presentation'
export function enrollmentLabel(status: string) {
  const labels: Record<string, string> = {
    requested: '已申请登记',
    capturing: '正在现场采集',
    activating: '待管理员确认激活',
    failed: '登记未完成',
    completed: '登记完成',
    none: '尚未登记'
  }
  return labels[status] || '状态待确认'
}
export function enrollmentSummary(door: DoorGrant) {
  const status = door.enrollment_status
  if (!door.enrolled) return enrollmentLabel(status)
  if (status === 'completed' || status === 'none') return '人脸已登记'
  return '人脸已登记 · ' + (status === 'requested' ? '已申请更新' : enrollmentLabel(status))
}
export function entryLabel(entry: Entry) {
  if (entry.status === 'executed')
    return entry.execution_mode === 'SIMULATED'
      ? '模拟锁已解锁'
      : entry.execution_mode === 'PHYSICAL'
        ? '锁具已确认解锁'
        : '执行已回执'
  const labels: Record<string, string> = {
    verifying: '正在验证',
    unconfirmed: '执行结果未确认',
    denied: '通行未获准',
    pending: '已授权，等待执行',
    failed: '执行失败',
    revoked: '授权已撤回',
    expired: '已过期',
    superseded: '已由新指令取代'
  }
  return [labels[entry.status] || '结果待确认', historicalReceipt(entry)]
    .filter(Boolean)
    .join(' · ')
}
export function entryReason(reason: string | null) {
  const labels: Record<string, string> = {
    FACE_UNKNOWN: '未识别到登记身份',
    LIVENESS_FAILED: '活体检测未通过',
    ACCESS_DENIED: '无此门通行资格',
    MULTIPLE_FACES: '画面中有多张人脸',
    FACE_MISSING: '未检测到人脸',
    ENROLLMENT_INACTIVE: '登记未生效',
    DEVICE_UNAVAILABLE: '设备暂不可用',
    CHALLENGE_EXPIRED: '验证已过期',
    ACTUATOR_UNAVAILABLE: '锁具不可用',
    FEEDBACK_MISMATCH: '锁具反馈与指令不符',
    ACTUATION_FAILED: '锁具执行失败',
    COMMAND_INTERRUPTED: '执行中断或反馈未确认'
  }
  return reason ? labels[reason] || '请核查事件详情' : ''
}
