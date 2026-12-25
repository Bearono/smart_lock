import {
  consumeDoorToken,
  readReceipt,
  retryDelay,
  validCredential,
  validId
} from '../door/doorFlow.js'
import { errorMessage } from '../../shared/lib/presentation.js'

export function createGuestFlow(state, api) {
  let exchangeId = '',
    exchangeCode = '',
    credentialExpiry = 0,
    queryOnly = false,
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
      let recovered
      if (queryOnly && !api.queryOutcome) throw new Error('Receipt lookup unavailable')
      if (state.credential && api.queryOutcome) {
        // Even an expired token can identify its original command. A failed
        // lookup is not permission to submit another request.
        state.stage = 'recover'
        try {
          recovered = await readReceipt(state.credential, api.queryOutcome)
        } catch (failure) {
          const { status, data } = failure.response ?? {}
          // A gateway 404 or a missing command record is not a negative receipt.
          const absent =
            data?.code === 'NO_ACCEPTED_COMMAND' ||
            (data?.code === undefined && data?.msg === 'No accepted command for this credential')
          if (queryOnly || status !== 404 || !absent) throw failure
        }
        if (state.disposed) return
      }
      if (
        !recovered &&
        (!state.credential || (credentialExpiry && Date.now() >= credentialExpiry))
      ) {
        state.stage = 'verify'
        const response = await api.verifyGuest(code, exchangeId)
        if (state.disposed) return
        if (
          !validCredential(response.data) ||
          (response.data.command_id != null && !validId(response.data.command_id))
        )
          throw new Error('Invalid guest credential')
        state.credential = response.data
        credentialExpiry = Number.isFinite(response.data.expires_in)
          ? Date.now() + response.data.expires_in * 1000
          : 0
        issued = true
      }
      state.stage = 'submit'
      const result =
        recovered ??
        (state.credential.command_id
          ? state.credential
          : await consumeDoorToken(state.credential, api.consumeToken, api.queryOutcome))
      if (state.disposed) return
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
      if (
        state.stage === 'submit' &&
        (response?.data?.code === 'UNLOCK_TOKEN_USED' ||
          response?.data?.msg === 'Unlock token already used')
      )
        queryOnly = true
      // A 409 can also mean expiry. A confirmed use must remain read-only,
      // even if a later lookup contradicts the original acceptance.
      const alreadyUsed = queryOnly || (state.stage === 'submit' && status === 409)
      const definitive =
        !alreadyUsed &&
        state.stage !== 'recover' &&
        status >= 400 &&
        status < 500 &&
        ![408, 425, 429].includes(status)
      if (definitive) state.credential = null
      if (status === 429) {
        const wait = retryDelay(response, Date.now())
        state.retryAt = Date.now() + wait
        retryTimer = setTimeout(clearDelay, wait)
      }
      state.uncertain = !definitive && status !== 429 && !issued
      state.error = alreadyUsed
        ? '凭据已提交，请继续本次通行以查询原命令。'
        : errorMessage(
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
    queryOnly = false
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
