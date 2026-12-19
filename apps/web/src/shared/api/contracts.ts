/** Runtime contracts at the network boundary; never trust an HTTP type assertion. */
export interface Device {
  device_id: string
  display_name: string | null
  reported_status: 'LOCKED' | 'UNLOCKED' | 'UNKNOWN'
  camera_status: 'ONLINE' | 'OFFLINE' | 'ERROR' | 'UNKNOWN'
  actuator_status: 'AVAILABLE' | 'UNAVAILABLE' | 'ERROR' | 'UNKNOWN'
  execution_mode: 'PHYSICAL' | 'SIMULATED' | 'UNKNOWN'
  is_online: boolean
  enabled: boolean
  battery: number | null
  last_update: string | null
}
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error('服务返回了无效数据')
  return value as Record<string, unknown>
}
function nullableString(value: unknown): string | null {
  if (value == null) return null
  if (typeof value !== 'string') throw new Error('服务返回了无效文本')
  return value
}
export function parseDevice(value: unknown): Device {
  const item = object(value)
  if (typeof item.device_id !== 'string' || !item.device_id || typeof item.is_online !== 'boolean')
    throw new Error('设备信息不完整，请重新获取')
  const lock = ['LOCKED', 'UNLOCKED', 'UNKNOWN'].includes(String(item.reported_status))
    ? item.reported_status
    : 'UNKNOWN'
  const camera = ['ONLINE', 'OFFLINE', 'ERROR', 'UNKNOWN'].includes(String(item.camera_status))
    ? item.camera_status
    : 'UNKNOWN'
  return {
    device_id: item.device_id,
    display_name: nullableString(item.display_name),
    reported_status: lock as Device['reported_status'],
    camera_status: camera as Device['camera_status'],
    actuator_status: (['AVAILABLE', 'UNAVAILABLE', 'ERROR', 'UNKNOWN'].includes(
      String(item.actuator_status)
    )
      ? item.actuator_status
      : 'UNKNOWN') as Device['actuator_status'],
    execution_mode: (['PHYSICAL', 'SIMULATED', 'UNKNOWN'].includes(String(item.execution_mode))
      ? item.execution_mode
      : 'UNKNOWN') as Device['execution_mode'],
    is_online: item.is_online,
    enabled: item.enabled === undefined || item.enabled === true,
    battery:
      typeof item.battery === 'number' &&
      Number.isInteger(item.battery) &&
      item.battery >= 0 &&
      item.battery <= 100
        ? item.battery
        : null,
    last_update: nullableString(item.last_update)
  }
}
export function parseDevices(value: unknown): Device[] {
  if (!Array.isArray(value)) throw new Error('设备列表格式不正确')
  return value.map(parseDevice)
}
