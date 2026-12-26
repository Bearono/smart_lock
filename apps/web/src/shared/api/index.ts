import axios, { type AxiosResponse } from 'axios'
import { parseDevice, parseDevices, type Device } from './contracts.ts'
import { clearAccount } from '../lib/account.ts'
import type { Alarm, AlarmHistory, AlarmStatus } from './records'

const API_BASE = import.meta.env.VITE_API_BASE || ''

const api = axios.create({
  baseURL: API_BASE,
  timeout: 30000,
  withCredentials: true,
  xsrfCookieName: 'smartlock_csrf',
  xsrfHeaderName: 'X-CSRF-TOKEN',
  headers: { 'Content-Type': 'application/json' }
})

const PUBLIC_401_PATHS = [
  '/api/account/password',
  '/api/account/session',
  '/api/mfa/guest/verify',
  '/api/lock/unlock-token/verify',
  '/api/lock/command-status',
  '/api/login/pre',
  '/api/login/mfa/verify',
  '/api/login/mfa/bind'
]

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const url = error.config?.url || ''
    const isPublic = PUBLIC_401_PATHS.some((p) => url.includes(p))
    if (
      url !== '/api/account/session' &&
      error.response?.status === 401 &&
      (!isPublic || error.response?.data?.code === 'LOGIN_REQUIRED')
    ) {
      clearAccount()
      window.location.href = '/'
    }
    return Promise.reject(error)
  }
)

export const auth = {
  session: () => api.get('/api/account/session', { timeout: 5000 }),
  logout: () => api.post('/api/logout'),
  changePassword: (currentPassword: string, newPassword: string, code?: string) =>
    api.post('/api/account/password', {
      current_password: currentPassword,
      new_password: newPassword,
      code
    }),
  register: (username: string, password: string) =>
    api.post('/api/register', { username, password }),
  prelogin: (username: string, password: string) =>
    api.post(
      '/api/login/pre',
      { username, password },
      { headers: { 'X-SmartLock-Session': 'browser' } }
    ),
  verifyMfa: (preToken: string, code: string) =>
    api.post(
      '/api/login/mfa/verify',
      { pre_token: preToken, code },
      {
        headers: { 'X-SmartLock-Session': 'browser' }
      }
    ),
  bindTotpWithPreToken: (preToken: string, code: string) =>
    api.post(
      '/api/login/mfa/bind',
      { pre_token: preToken, code },
      {
        headers: { 'X-SmartLock-Session': 'browser' }
      }
    )
}

export const lock = {
  getCommand: (commandId: string, signal?: AbortSignal) =>
    api.get(`/api/lock/commands/${encodeURIComponent(commandId)}`, { timeout: 5000, signal }),
  getTokenCommand: (unlockToken: string, deviceId: string | undefined, signal?: AbortSignal) =>
    api.post(
      '/api/lock/command-status',
      { unlock_token: unlockToken, device_id: deviceId },
      { timeout: 5000, signal }
    ),
  consumeToken: (unlockToken: string, deviceId: string | undefined) =>
    api.post('/api/lock/unlock-token/verify', { unlock_token: unlockToken, device_id: deviceId }),
  getHistory: (page = 1, perPage = 10, deviceId?: string) =>
    api.get('/api/lock/history', {
      params: { page, per_page: perPage, device_id: deviceId || undefined }
    })
}

async function getStatus(deviceId: string): Promise<AxiosResponse<Device>>
async function getStatus(): Promise<AxiosResponse<Device[]>>
async function getStatus(deviceId?: string): Promise<AxiosResponse<Device | Device[]>> {
  const response = await api.get('/api/device/status', {
    timeout: 5000,
    params: deviceId === undefined ? undefined : { device_id: deviceId }
  })
  return {
    ...response,
    data: deviceId === undefined ? parseDevices(response.data) : parseDevice(response.data)
  }
}
export const device = { getStatus }

export const mfa = {
  adminUnlock: (targetUsername: string) =>
    api.post('/api/mfa/admin/device/unlock', { target_username: targetUsername }),
  createGuest: (guestName: string, validHours = 24, maxUses = 1, deviceId: string | undefined) =>
    api.post('/api/mfa/guest/create', {
      guest_name: guestName.trim() || undefined,
      valid_hours: validHours,
      max_uses: maxUses,
      device_id: deviceId
    }),
  verifyGuest: (passCode: string, exchangeId: string) =>
    api.post('/api/mfa/guest/verify', { pass_code: passCode, exchange_id: exchangeId }),
  listGuest: () => api.get('/api/mfa/guest/list'),
  revokeGuest: (passId: number) => api.post(`/api/mfa/guest/revoke/${passId}`)
}

export const alarm = {
  list: async (
    status?: AlarmStatus,
    limit = 10,
    page = 1,
    deviceId?: string,
    emailStatus?: string
  ) => {
    const { data, headers } = await api.get<Alarm[]>('/api/alarms', {
      params: {
        status,
        limit,
        page,
        device_id: deviceId || undefined,
        email_status: emailStatus || undefined
      }
    })
    const total = Number(headers['x-total-count'])
    return {
      data: { items: data, total: Number.isSafeInteger(total) && total >= 0 ? total : data.length }
    }
  },
  history: (alarmId: number, before?: number) =>
    api.get<AlarmHistory>(`/api/alarms/${alarmId}/history`, { params: { before } }),
  update: (item: Alarm, status: AlarmStatus, note: string) =>
    api.patch(`/api/alarms/${item.id}`, {
      status,
      expected_status: item.status,
      expected_revision: item.revision,
      note: note.trim()
    })
}

export const media = {
  image: (path: string) => {
    if (!/^\/api\/media\/[a-f0-9]{32}\.jpg$/.test(path))
      return Promise.reject(new Error('Invalid private image path'))
    return api.get(path, { responseType: 'blob' })
  }
}

export const admin = {
  renameDevice: (deviceId: string, displayName: string) =>
    api.put(`/api/admin/devices/${encodeURIComponent(deviceId)}/name`, {
      display_name: displayName
    }),
  evidence: () => api.get('/api/admin/security/evidence'),
  userDevices: (userId: number) => api.get(`/api/admin/users/${userId}/devices`),
  setDeviceGrant: (userId: number, deviceId: string, granted: boolean) =>
    api.put(`/api/admin/users/${userId}/devices/${encodeURIComponent(deviceId)}`, { granted }),
  listUsers: (status?: string) => {
    const url = status ? `/api/admin/users?status=${status}` : '/api/admin/users'
    return api.get(url)
  },
  approve: (userId: number, expectedStatus: string) =>
    api.post(`/api/admin/users/${userId}/approve`, { expected_status: expectedStatus }),
  reject: (userId: number, expectedStatus: string) =>
    api.post(`/api/admin/users/${userId}/reject`, { expected_status: expectedStatus })
}

export default api
