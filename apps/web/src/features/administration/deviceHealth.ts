import type { Device } from '../../shared/api/contracts'

const connectionLabels: Record<Device['connection'], string> = {
  DISABLED: '设备未启用',
  NEVER_SEEN: '等待首次上报',
  CLOCK_SKEW: '上报时间异常',
  OFFLINE: '设备离线',
  ONLINE: '设备在线',
  UNKNOWN: '设备连接未知'
}

export function deviceHealth(door: Device, unavailable = false) {
  const connection = unavailable ? 'UNKNOWN' : door.connection
  const online = connection === 'ONLINE' && door.is_online
  const issues: string[] = []
  if (online) {
    if (door.camera_status !== 'ONLINE') {
      issues.push(
        { OFFLINE: '相机离线', ERROR: '相机异常', UNKNOWN: '相机状态未知' }[door.camera_status]
      )
    }
    if (door.actuator_status !== 'AVAILABLE') {
      issues.push(
        { ERROR: '执行器异常', UNKNOWN: '执行器状态未知', UNAVAILABLE: '执行器不可用' }[
          door.actuator_status
        ]
      )
    } else if (door.reported_status === 'UNKNOWN') issues.push('无锁舌反馈')
    if (door.execution_mode === 'UNKNOWN') issues.push('执行方式未知')
  }
  const attention = !unavailable && door.enabled && (!online || issues.length > 0)
  return {
    online,
    attention,
    label: connectionLabels[connection],
    tone: attention ? 'warning' : online ? 'success' : 'neutral',
    issues
  }
}
