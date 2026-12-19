import { consumeDoorToken } from '../door/doorFlow.js'
import { errorMessage } from '../../shared/lib/presentation.js'

export function createGuestFlow(state, api) {
  let exchangeId = '',
    exchangeCode = '',
    credentialExpiry = 0,
    retryTimer
  function clearDelay() {
    clearTimeout(retryTimer)
    state.retryAt = 0
  }
  async function submit() {
    const code = state.code.trim()
    if (state.busy || state.disposed || !code || state.retryAt > Date.now()) return
    clearDelay()
    if (exchangeCode !== code) {
      exchangeCode = code
      exchangeId = Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
        n.toString(16).padStart(2, '0')
      ).join('')
    }
    state.uncertain = false
    state.busy = true
    state.error = ''
    let issued = !!state.credential
    try {
      if (!state.credential || (credentialExpiry && Date.now() >= credentialExpiry)) {
        state.stage = 'verify'
        const response = await api.verifyGuest(code, exchangeId)
        if (state.disposed) return
        state.credential = response.data
        credentialExpiry = Number.isFinite(response.data.expires_in)
          ? Date.now() + response.data.expires_in * 1000
          : 0
        issued = true
      }
      state.stage = 'submit'
      const result = state.credential.command_id
        ? state.credential
        : await consumeDoorToken(state.credential, api.consumeToken, api.queryOutcome)
      if (state.disposed) return
      if (!result.command_id) throw new Error('服务端未返回命令回执，请查询原操作')
      state.receipt = state.credential
      state.credential = null
      state.code = ''
      state.commandId = result.command_id
      state.stage = 'receipt'
      state.status = 'pending'
    } catch (failure) {
      if (state.disposed) return
      const response = failure.response
      const status = response?.status
      const definitive = status >= 400 && status < 500 && ![408, 425, 429].includes(status)
      if (definitive) state.credential = null
      if (status === 429) {
        const header = response.headers?.['retry-after']
        const delay = /^\d+$/.test(header) ? Number(header) * 1000 : Date.parse(header) - Date.now()
        const wait = Number.isFinite(delay) ? Math.max(1000, delay) : 1000
        state.retryAt = Date.now() + wait
        retryTimer = setTimeout(clearDelay, wait)
      }
      state.uncertain = !definitive && status !== 429 && !issued
      state.error = errorMessage(
        failure,
        state.credential
          ? '提交结果未确认，请继续本次通行以查询原命令。'
          : '验证结果未确认，请继续本次通行以恢复本次兑换。'
      )
      state.stage = state.credential ? 'recover' : 'idle'
    } finally {
      if (!state.disposed) state.busy = false
    }
  }
  function reset() {
    clearDelay()
    exchangeCode = ''
    exchangeId = ''
    credentialExpiry = 0
    state.credential = null
    state.receipt = null
    state.commandId = ''
    state.code = ''
    state.error = ''
    state.stage = 'idle'
    state.uncertain = false
  }
  function dispose() {
    state.disposed = true
    reset()
  }
  return { submit, reset, dispose }
}
