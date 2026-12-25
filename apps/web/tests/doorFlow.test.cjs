const assert = require('node:assert/strict')
const { test } = require('node:test')
const credential = { unlock_token: 'test-token', device_id: 'door_a' }
const accepted = {
  data: { command_id: 'original-command', command_accepted: true, hardware_confirmed: false }
}
const flush = () => new Promise((resolve) => setImmediate(resolve))
async function modules() {
  const flow = await import('../src/features/door/doorFlow.js')
  const guest = await import('../src/features/guests/guestFlow.js')
  const status = await import('../src/features/door/commandStatus.js')
  return { ...flow, ...guest, ...status }
}
function state() {
  return {
    code: 'guest-code',
    busy: false,
    credential: null,
    commandId: '',
    stage: 'idle',
    error: '',
    disposed: false
  }
}

test('token issuance alone cannot acknowledge a command', async () => {
  const { consumeDoorToken } = await modules()
  await assert.rejects(consumeDoorToken(credential, async () => ({ data: {} })))
  await assert.rejects(consumeDoorToken({}, async () => accepted))
  assert.deepEqual(await consumeDoorToken(credential, async () => accepted), accepted.data)
})
test('guest awaits consumption and overlapping clicks do not spend another quota', async () => {
  const { createGuestFlow } = await modules()
  let finish,
    verified = 0,
    consumed = 0
  const current = state()
  const flow = createGuestFlow(current, {
    verifyGuest: async () => {
      verified++
      return { data: credential }
    },
    consumeToken: () => {
      consumed++
      return new Promise((resolve) => {
        finish = resolve
      })
    }
  })
  const pending = flow.submit()
  await flush()
  assert.equal(current.commandId, '')
  await flow.submit()
  assert.equal(verified, 1)
  assert.equal(consumed, 1)
  finish(accepted)
  await pending
  assert.equal(current.commandId, 'original-command')
  assert.equal(current.stage, 'receipt')
  assert.equal(current.code, '')
  assert.equal(current.credential, null)
})
test('guest recovers using the same credential without a second verification', async () => {
  const { createGuestFlow } = await modules()
  let verified = 0,
    attempts = 0
  const current = state()
  const flow = createGuestFlow(current, {
    verifyGuest: async () => {
      verified++
      return { data: credential }
    },
    consumeToken: async () => {
      if (++attempts === 1) throw new Error('offline')
      return accepted
    }
  })
  await flow.submit()
  assert.equal(current.stage, 'recover')
  assert.deepEqual(current.credential, credential)
  await flow.submit()
  assert.equal(verified, 1)
  assert.equal(current.commandId, 'original-command')
})
test('lost consumption response returns the original receipt', async () => {
  const { consumeDoorToken } = await modules()
  let consumed = 0
  const result = await consumeDoorToken(
    credential,
    async () => {
      consumed++
      throw new Error('response lost')
    },
    async (token, device) => {
      assert.equal(token, credential.unlock_token)
      assert.equal(device, 'door_a')
      return { data: { id: 'original-command', status: 'pending', hardware_confirmed: false } }
    }
  )
  assert.equal(consumed, 1)
  assert.equal(result.command_id, 'original-command')
  assert.equal(result.hardware_confirmed, false)
})

test('a limited visitor retries the same reservation after the server delay, even when the token expires', async (t) => {
  const { createGuestFlow } = await modules()
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 10000 })
  const ids = [],
    tokens = []
  const current = state()
  const flow = createGuestFlow(current, {
    verifyGuest: async (_code, id) => {
      ids.push(id)
      return { data: { ...credential, unlock_token: 'token-' + ids.length, expires_in: 1 } }
    },
    consumeToken: async (token) => {
      tokens.push(token)
      if (tokens.length === 1) throw { response: { status: 429, headers: { 'retry-after': '2' } } }
      return accepted
    }
  })
  await flow.submit()
  assert.equal(current.credential.unlock_token, 'token-1')
  await flow.submit()
  assert.equal(tokens.length, 1)
  t.mock.timers.tick(2000)
  await flow.submit()
  assert.deepEqual(ids, [ids[0], ids[0]])
  assert.match(ids[0], /^[a-f0-9]{32}$/)
  assert.deepEqual(tokens, ['token-1', 'token-2'])
  assert.equal(current.commandId, 'original-command')
})
test('unavailable receipt recovery preserves the original error', async () => {
  const { consumeDoorToken } = await modules()
  const original = new Error('network')
  await assert.rejects(
    consumeDoorToken(
      credential,
      async () => {
        throw original
      },
      async () => {
        throw new Error('unavailable')
      }
    ),
    (failure) => failure === original
  )
})
test('lost guest verification response is marked uncertain and never retried automatically', async () => {
  const { createGuestFlow } = await modules()
  let calls = 0,
    consumed = 0
  const current = state()
  const flow = createGuestFlow(current, {
    verifyGuest: async () => {
      calls++
      throw new Error('lost response')
    },
    consumeToken: async () => {
      consumed++
    }
  })
  await flow.submit()
  await flush()
  assert.equal(current.uncertain, true)
  assert.equal(calls, 1)
  assert.equal(consumed, 0)
})
test('disposed guest ignores late credentials and does not issue a command', async () => {
  const { createGuestFlow } = await modules()
  let finish,
    consumed = 0
  const current = state()
  const flow = createGuestFlow(current, {
    verifyGuest: () =>
      new Promise((resolve) => {
        finish = resolve
      }),
    consumeToken: async () => {
      consumed++
      return accepted
    }
  })
  const pending = flow.submit()
  flow.dispose()
  finish({ data: credential })
  await pending
  assert.equal(current.credential, null)
  assert.equal(consumed, 0)
  assert.equal(current.commandId, '')
})
test('explicit authorization failure clears recoverable capability', async () => {
  const { createGuestFlow } = await modules()
  const current = state()
  current.credential = credential
  const flow = createGuestFlow(current, {
    consumeToken: async () => {
      throw { response: { status: 403 } }
    }
  })
  await flow.submit()
  assert.equal(current.credential, null)
  assert.equal(current.stage, 'idle')
})
test('execution success requires explicit physical or simulated confirmation', async () => {
  const { normalizeCommandStatus } = await modules()
  assert.equal(normalizeCommandStatus({ status: 'executed', hardware_confirmed: true }), 'executed')
  assert.equal(normalizeCommandStatus({ status: 'executed', hardware_confirmed: false }), 'unknown')
  const simulated = {
    status: 'executed',
    execution_mode: 'SIMULATED',
    execution_confirmed: true,
    simulation_confirmed: true,
    hardware_confirmed: false
  }
  assert.equal(normalizeCommandStatus(simulated), 'executed')
  assert.equal(normalizeCommandStatus({ ...simulated, simulation_confirmed: false }), 'unknown')
  assert.equal(normalizeCommandStatus({ ...simulated, hardware_confirmed: true }), 'unknown')
  for (const status of ['pending', 'failed', 'unconfirmed', 'expired', 'revoked', 'superseded'])
    assert.equal(normalizeCommandStatus({ status }), status)
  assert.equal(normalizeCommandStatus({ status: 'unrecognized' }), 'unknown')
})

test('guest recovers an earlier receipt after expiry without verifying or consuming again', async (t) => {
  const { createGuestFlow } = await modules()
  t.mock.timers.enable({ apis: ['Date'], now: 10000 })
  const current = state()
  let verified = 0,
    consumed = 0,
    reads = 0
  const flow = createGuestFlow(current, {
    async verifyGuest() {
      verified++
      return { data: { ...credential, expires_in: 1 } }
    },
    async consumeToken() {
      consumed++
      throw new Error('response lost')
    },
    async queryOutcome() {
      if (++reads < 3) throw new Error('offline')
      return { data: { id: 'old', status: 'revoked' } }
    }
  })
  await flow.submit()
  t.mock.timers.tick(2000)
  await flow.submit()
  assert.equal(current.stage, 'recover')
  await flow.submit()
  assert.equal(current.commandId, 'old')
  assert.deepEqual([verified, consumed, reads], [1, 1, 3])
})

test('ambiguous wire values never imply hardware execution', async () => {
  const { normalizeCommandStatus, consumeDoorToken } = await modules()
  for (const bad of [
    { status: ['executed'] },
    { execution_mode: 'UNKNOWN' },
    { simulation_confirmed: true },
    { execution_confirmed: false }
  ]) {
    assert.equal(
      normalizeCommandStatus({ status: 'executed', hardware_confirmed: true, ...bad }),
      'unknown'
    )
  }
  await assert.rejects(
    consumeDoorToken(credential, async () => ({ data: { command_accepted: true, command_id: [] } }))
  )
})

test('only an explicit no-command reply allows another consumption attempt', async () => {
  const { createGuestFlow } = await modules()
  for (const [body, retry] of [
    [undefined, false],
    [{ msg: 'Command not found' }, false],
    [{ code: 'NO_ACCEPTED_COMMAND' }, true],
    [{ msg: 'No accepted command for this credential' }, true]
  ]) {
    const current = state()
    current.credential = credential
    let calls = 0
    const flow = createGuestFlow(current, {
      async queryOutcome() {
        throw { response: { status: 404, data: body } }
      },
      async consumeToken() {
        calls++
        return accepted
      }
    })
    await flow.submit()
    assert.equal(calls, Number(retry))
    assert.equal(current.stage, retry ? 'receipt' : 'recover')
    if (!retry) assert.deepEqual(current.credential, credential)
  }
})

test('a used credential with an unreachable receipt remains available for read-only recovery', async () => {
  const { createGuestFlow } = await modules()
  let reads = 0,
    writes = 0
  const current = state()
  const flow = createGuestFlow(current, {
    async verifyGuest() {
      return { data: credential }
    },
    async consumeToken() {
      writes++
      throw { response: { status: 401, data: { msg: 'Unlock token already used' } } }
    },
    async queryOutcome() {
      if (++reads === 1) throw new Error('offline')
      if (reads === 2) throw { response: { status: 404, data: { code: 'NO_ACCEPTED_COMMAND' } } }
      return { data: { id: 'original-command' } }
    }
  })
  await flow.submit()
  assert.equal(current.stage, 'recover')
  await flow.submit()
  assert.equal(current.stage, 'recover')
  assert.equal(writes, 1)
  await flow.submit()
  assert.equal(current.commandId, 'original-command')
  assert.equal(writes, 1)
})

test('a receipt cannot be associated with a different device', async () => {
  const { consumeDoorToken } = await modules()
  await assert.rejects(
    consumeDoorToken(credential, async () => ({ data: { ...accepted.data, device_id: 'door_b' } }))
  )
})

test('a failed or cancelled recovery never submits a new command in the background', async () => {
  const { createGuestFlow } = await modules()
  const current = state()
  current.credential = credential
  let reject,
    writes = 0
  const flow = createGuestFlow(current, {
    queryOutcome: () =>
      new Promise((_, fail) => {
        reject = fail
      }),
    async consumeToken() {
      writes++
      return accepted
    }
  })
  const pending = flow.submit()
  flow.dispose()
  reject({ response: { status: 404, data: { code: 'NO_ACCEPTED_COMMAND' } } })
  await pending
  assert.equal(writes, 0)
  assert.equal(current.credential, null)
})
