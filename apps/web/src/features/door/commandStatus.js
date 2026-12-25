import { historicalReceipt } from '../../shared/lib/presentation.js'

export const commandLabels = Object.freeze({
  pending: '命令已提交，正在等待设备执行确认',
  unconfirmed: '执行结果未确认，请核查设备记录',
  executed: '设备已确认本次命令执行',
  failed: '设备报告执行失败',
  expired: '命令已过期，未取得执行确认',
  revoked: '命令授权已撤销',
  superseded: '命令已被后续请求替代',
  unknown: '暂未确认执行结果。请查询原命令并核查设备状态。'
})

export function normalizeCommandStatus(data) {
  const status = data?.status
  if (typeof status !== 'string' || !Object.hasOwn(commandLabels, status)) return 'unknown'
  if (status === 'executed') {
    const simulated =
      data.execution_mode === 'SIMULATED' &&
      data.execution_confirmed === true &&
      data.simulation_confirmed === true &&
      data.hardware_confirmed === false
    const physical =
      (data.execution_mode === undefined || data.execution_mode === 'PHYSICAL') &&
      (data.execution_confirmed === undefined || data.execution_confirmed === true) &&
      (data.simulation_confirmed === undefined || data.simulation_confirmed === false) &&
      data.hardware_confirmed === true
    if (!simulated && !physical) return 'unknown'
  }
  return status
}

export function commandDetail(data) {
  const history = historicalReceipt(data)
  if (history) return history
  if (!['failed', 'unconfirmed'].includes(data?.status)) return ''
  const messages = {
    ACTUATOR_UNAVAILABLE:
      '本次操作已获授权，设备尚未接入锁具，无法执行实体开锁。请连接锁具驱动与状态反馈后再试。',
    FEEDBACK_MISMATCH: '设备未取得与目标一致的锁具反馈，请检查锁具和传感器。',
    ACTUATION_FAILED: '锁具动作未完成，请检查设备与驱动。系统不会自动重复开锁。',
    COMMAND_INTERRUPTED: '设备执行中断或未及时收到反馈，请现场核查锁具状态。'
  }
  const reason = data.failure_reason
  return typeof reason === 'string' && Object.hasOwn(messages, reason) ? messages[reason] : ''
}
