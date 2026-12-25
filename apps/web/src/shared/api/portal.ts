import api from './index'

export interface DoorGrant {
  device_id: string
  display_name: string | null
  granted: boolean
  locked?: boolean
  enabled?: boolean
  enrolled: boolean
  enrollment_status: string
  request_ref?: string | null
}
export interface Overview {
  doors: DoorGrant[]
  pending_request: boolean
  request_ref?: string | null
}
export interface Enrollment {
  user_id: number
  username: string
  device_id: string | null
  display_name: string | null
  enrolled: boolean
  status: string
  resume_attempt?: string | null
  request_ref?: string | null
  updated_at: string
}
export interface Entry {
  attempt_id: string
  device_id: string
  username: string | null
  time: string
  status: string
  reason: string | null
  command_id: string | null
  receipt_status?: string | null
  execution_mode: string
}
export interface Observation {
  device_id: string
  reported_status: string
  execution_mode: string
  stage: string
  observed_at: string
}
export const portal = {
  overview: () => api.get<Overview>('/api/resident/overview'),
  requestEnrollment: (deviceId?: string) =>
    api.post('/api/resident/enrollments', { device_id: deviceId }),
  cancelEnrollment: (requestRef: string, deviceId?: string) =>
    api.post('/api/resident/enrollments/cancel', { request_ref: requestRef, device_id: deviceId }),
  declineEnrollment: (item: Enrollment) =>
    api.post('/api/admin/enrollments/decline', {
      user_id: item.user_id,
      device_id: item.device_id,
      request_ref: item.request_ref
    }),
  enrollments: (userId?: number) =>
    api.get<{ items: Enrollment[] }>('/api/admin/enrollments', { params: { user_id: userId } }),
  enroll: (userId: number, deviceId: string, resumeAttempt?: string) =>
    api.post(
      '/api/admin/enrollments/start',
      { user_id: userId, device_id: deviceId, resume_attempt: resumeAttempt },
      { timeout: 55000 }
    ),
  importEnrollment: (userId: number, deviceId: string, templateName: string) =>
    api.post(
      '/api/admin/enrollments/import',
      { user_id: userId, device_id: deviceId, template_name: templateName },
      { timeout: 45000 }
    ),
  entries: (admin: boolean, page = 1, perPage = 20, deviceId?: string, signal?: AbortSignal) =>
    api.get<{ items: Entry[]; total: number; page: number; per_page: number }>(
      admin ? '/api/admin/entries' : '/api/resident/entries',
      { signal, params: { page, per_page: perPage, device_id: deviceId } }
    ),
  demo: (id: string, signal: AbortSignal) =>
    api.get<Observation>(`/api/admin/devices/${encodeURIComponent(id)}/demo`, {
      signal,
      timeout: 6000
    }),
  preview: (id: string, signal: AbortSignal) =>
    api.get<Blob>(`/api/admin/devices/${encodeURIComponent(id)}/preview`, {
      responseType: 'blob',
      signal,
      timeout: 6000
    })
}
