export function validId(value) {
  return typeof value === 'string' && value.trim().length > 0
}

export function validCredential(credential) {
  return validId(credential?.unlock_token) && validId(credential?.device_id)
}

export function retryDelay(response, now) {
  const value = response?.headers?.['retry-after']
  const milliseconds = /^\d+$/.test(value) ? Number(value) * 1000 : Date.parse(value) - now
  // Browsers use signed 32-bit timer delays. Overflow would retry immediately.
  return Number.isFinite(milliseconds) ? Math.min(2147483647, Math.max(1000, milliseconds)) : 1000
}

export function matchesDevice(data, credential) {
  return data?.device_id === undefined || data.device_id === credential?.device_id
}

export async function readReceipt(credential, queryOutcome) {
  const { data } = await queryOutcome(credential.unlock_token, credential.device_id)
  if (!validId(data?.id) || !matchesDevice(data, credential))
    throw new Error('Invalid command receipt')
  return { ...data, command_id: data.id, command_accepted: true }
}

// Keep issued credentials until consumption succeeds, so network failures can be retried.
export async function consumeDoorToken(credential, consume, queryOutcome) {
  if (!validCredential(credential)) {
    throw new Error('Missing unlock credential; start authentication again')
  }
  let response
  try {
    response = await consume(credential.unlock_token, credential.device_id)
  } catch (error) {
    // A lost response is ambiguous. Recover the original receipt without issuing
    // a second command or consuming another guest allowance.
    if (queryOutcome && error.response?.status !== 429) {
      try {
        return await readReceipt(credential, queryOutcome)
      } catch {
        /* Preserve the original actionable error. */
      }
    }
    throw error
  }
  if (
    response.data?.command_accepted !== true ||
    !validId(response.data.command_id) ||
    !matchesDevice(response.data, credential)
  ) {
    throw new Error('The backend did not acknowledge the unlock command')
  }
  return response.data
}
