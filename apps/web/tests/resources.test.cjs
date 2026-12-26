const assert = require('node:assert/strict')
const { test } = require('node:test')
const { effectScope } = require('vue')

test('the most recent resource owns data, error, busy state and the resolved value', async () => {
  const { useResource } = await import('../src/shared/lib/useResource.ts')
  const scope = effectScope()
  const queue = []
  const resource = scope.run(() =>
    useResource(() => new Promise((resolve, reject) => queue.push({ resolve, reject })), [])
  )
  const old = resource.load()
  const current = resource.load()
  queue[0].resolve({ data: ['old'] })
  assert.equal(await old, undefined)
  assert.equal(resource.loading.value, true)
  assert.deepEqual(resource.data.value, [])
  queue[1].resolve({ data: ['current'] })
  assert.deepEqual(await current, ['current'])
  const late = resource.load()
  resource.reset()
  queue[2].reject(new Error('failed'))
  await late
  assert.equal(resource.error.value, '')
  assert.equal(resource.loading.value, false)
  assert.deepEqual(resource.data.value, [])
  const final = resource.load()
  scope.stop()
  queue[3].resolve({ data: ['unmounted'] })
  assert.equal(await final, undefined)
  assert.equal(resource.loading.value, false)
  assert.deepEqual(resource.data.value, [])
  await resource.load()
  assert.equal(queue.length, 4)
})

test('a failed refresh keeps measurements untrusted until a new request succeeds', async () => {
  const { useResource } = await import('../src/shared/lib/useResource.ts')
  const scope = effectScope()
  const resource = scope.run(() =>
    useResource(async (available) => {
      if (!available) throw new Error('offline')
      return { data: 42 }
    }, 0)
  )
  await resource.load(false)
  assert.ok(resource.error.value)
  const retry = resource.load(true)
  assert.ok(resource.error.value)
  await retry
  assert.equal(resource.error.value, '')
  assert.equal(resource.data.value, 42)
  scope.stop()
})

test('malformed telemetry and disabled devices cannot produce trusted indications', async () => {
  const { parseDevice, parseDevices } = await import('../src/shared/api/contracts.ts')
  const valid = {
    device_id: 'door_a',
    is_online: true,
    reported_status: 'LOCKED',
    execution_mode: 'PHYSICAL'
  }
  assert.equal(parseDevice(valid).reported_status, 'LOCKED')
  assert.equal(parseDevice({ ...valid, enabled: false }).is_online, false)
  const parsed = parseDevice({
    ...valid,
    reported_status: ['LOCKED'],
    camera_status: ['ONLINE'],
    actuator_status: ['AVAILABLE'],
    execution_mode: ['PHYSICAL']
  })
  for (const field of ['reported_status', 'camera_status', 'actuator_status', 'execution_mode'])
    assert.equal(parsed[field], 'UNKNOWN')
  assert.throws(() => parseDevices([{ ...valid, device_id: ' ' }]))
  assert.throws(() => parseDevice({ ...valid, is_online: 'yes' }))
})

test('connection, hardware feedback and attention remain independent', async () => {
  const { parseDevice } = await import('../src/shared/api/contracts.ts')
  const { deviceHealth } = await import('../src/features/administration/deviceHealth.ts')
  const report = {
    device_id: 'front',
    is_online: true,
    enabled: true,
    connection: 'ONLINE',
    reported_status: 'LOCKED',
    camera_status: 'ONLINE',
    actuator_status: 'AVAILABLE',
    execution_mode: 'SIMULATED',
    battery: 0
  }
  const good = parseDevice(report)
  assert.equal(deviceHealth(good).attention, false)
  assert.equal(good.battery, 0)
  assert.equal(deviceHealth(good, true).online, false)
  const broken = parseDevice({ ...report, actuator_status: 'ERROR' })
  assert.equal(broken.reported_status, 'UNKNOWN')
  assert.equal(deviceHealth(broken).attention, true)
  assert.equal(deviceHealth(broken).online, true)
  for (const connection of ['NEVER_SEEN', 'CLOCK_SKEW', 'OFFLINE', 'other', ['ONLINE']]) {
    const parsed = parseDevice({ ...report, connection })
    assert.equal(parsed.is_online, false)
    assert.equal(parsed.battery, null)
    assert.equal(parsed.reported_status, 'UNKNOWN')
    assert.equal(parsed.execution_mode, 'UNKNOWN')
    assert.equal(deviceHealth(parsed).attention, true)
  }
  const disabled = parseDevice({ ...report, enabled: false })
  assert.equal(disabled.reported_status, 'UNKNOWN')
  assert.equal(deviceHealth(disabled).attention, false)
})

test('a stale session lookup cannot clear a newer login', async () => {
  const { setAccount, clearAccount, ensureAccount, account } = await import(
    '../src/shared/lib/account.ts'
  )
  clearAccount()
  let finish
  let calls = 0
  function session() {
    calls++
    return new Promise((resolve) => {
      finish = resolve
    })
  }
  const old = ensureAccount(session)
  const second = ensureAccount(session)
  assert.equal(calls, 1)
  setAccount('alice', 'admin')
  finish({ data: { username: 'other', role: 'user' } })
  await Promise.all([old, second])
  assert.equal(account.username, 'alice')
  assert.throws(() => setAccount('', 'admin'))
  assert.throws(() => setAccount('alice', 'owner'))
  clearAccount()
  const pending = ensureAccount(session)
  clearAccount()
  finish({ data: { username: 'signed-out', role: 'user' } })
  assert.equal(await pending, false)
  assert.equal(account.loaded, false)
})

test('live observations expire independently of stalled requests and cannot revive after cancellation', async () => {
  const { readingLifetime, liveReading } = await import(
    '../src/features/administration/liveReading.ts'
  )
  assert.equal(readingLifetime('5000', 110), 2890)
  assert.equal(readingLifetime('320', 120), 200)
  assert.equal(readingLifetime(undefined, 0), 3000)
  for (const ttl of [0, 'invalid', -1, Infinity, 100]) assert.equal(readingLifetime(ttl, 100), 0)
  const controller = new AbortController()
  let expired = 0
  const reading = liveReading(controller.signal, () => expired++)
  assert.equal(reading.accept('1', 4000, performance.now()), true)
  reading.expire()
  assert.equal(reading.accept('1', 4000, performance.now()), false)
  assert.equal(reading.accept('2', 200, performance.now() - 800), false)
  assert.equal(expired, 2)
  assert.equal(reading.accept('3', 4000, performance.now()), true)
  controller.abort()
  assert.equal(reading.accept('4', 4000, performance.now()), false)
  reading.expire()
  assert.equal(expired, 2)
})
