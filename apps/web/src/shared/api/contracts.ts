/** Runtime contracts at the network boundary; never trust an HTTP type assertion. */
export interface Device {
  device_id: string
  display_name: string | null
  reported_status: 'LOCKED' | 'UNLOCKED' | 'UNKNOWN'
  camera_status: 'ONLINE' | 'OFFLINE' | 'ERROR' | 'UNKNOWN'
  actuator_status: 'AVAILABLE' | 'UNAVAILABLE' | 'ERROR' | 'UNKNOWN'
  execution_mode: 'PHYSICAL' | 'SIMULATED' | 'UNKNOWN'
  connection: 'ONLINE' | 'OFFLINE' | 'NEVER_SEEN' | 'DISABLED' | 'CLOCK_SKEW' | 'UNKNOWN'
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
function deviceState<T extends string>(value: unknown, allowed: readonly T[]): T | 'UNKNOWN' {
  return allowed.find((choice) => choice === value) ?? 'UNKNOWN'
}
export function parseDevice(value: unknown): Device {
  const item = object(value)
  if (
    typeof item.device_id !== 'string' ||
    !item.device_id.trim() ||
    typeof item.is_online !== 'boolean'
  )
    throw new Error('设备信息不完整，请重新获取')
  const enabled = item.enabled === undefined || item.enabled === true
  const connection = !enabled
    ? 'DISABLED'
    : item.connection === undefined
      ? item.is_online
        ? 'ONLINE'
        : 'OFFLINE'
      : deviceState(item.connection, ['ONLINE', 'OFFLINE', 'NEVER_SEEN', 'CLOCK_SKEW'])
  const online = connection === 'ONLINE' && item.is_online
  const actuator = online
    ? deviceState(item.actuator_status, ['AVAILABLE', 'UNAVAILABLE', 'ERROR'])
    : 'UNKNOWN'
  const feedback = online && actuator !== 'UNAVAILABLE' && actuator !== 'ERROR'
  return {
    connection: connection === 'ONLINE' && !online ? 'UNKNOWN' : connection,
    device_id: item.device_id,
    display_name: nullableString(item.display_name),
    reported_status: feedback
      ? deviceState(item.reported_status, ['LOCKED', 'UNLOCKED'])
      : 'UNKNOWN',
    camera_status: online
      ? deviceState(item.camera_status, ['ONLINE', 'OFFLINE', 'ERROR'])
      : 'UNKNOWN',
    actuator_status: actuator,
    execution_mode: online
      ? deviceState(item.execution_mode, ['PHYSICAL', 'SIMULATED'])
      : 'UNKNOWN',
    is_online: online,
    enabled,
    battery:
      online &&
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
