const assert = require('node:assert/strict')
const { before, test } = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
let helpers
before(async () => {
  helpers = {
    ...(await import('../src/features/door/commandStatus.js')),
    ...(await import('../src/features/door/doorFlow.js'))
  }
})

test('missing actuator receipt explains hardware boundary without reporting success', async () => {
  const state = tracker(async () => ({
    data: { status: 'failed', failure_reason: 'ACTUATOR_UNAVAILABLE' }
  }))
  state.instance.start()
  await flush()
  assert.equal(state.instance.status, 'failed')
  assert.match(state.instance.detail, /尚未接入锁具/)
  assert.deepEqual(state.events, [['settled', 'failed']])
})

test('a revoked command retains its later historical execution receipt without changing the authorization state', async () => {
  const state = tracker(async () => ({
    data: { status: 'revoked', receipt_status: 'executed', execution_mode: 'SIMULATED' }
  }))
  state.instance.start()
  await flush()
  assert.equal(state.instance.status, 'revoked')
  assert.match(state.instance.detail, /曾执行成功/)
})

function tracker(getCommand) {
  const root = path.join(__dirname, '../src')
  const { commandLabels, normalizeCommandStatus, commandDetail } = helpers
  const script = fs
    .readFileSync(path.join(root, 'features/door/CommandStatus.vue'), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/^import .*$/gm, '')
    .replace('export default', 'return')
  const timers = [],
    delays = [],
    events = []
  let now = 0
  const definition = new Function(
    'lock',
    'commandLabels',
    'normalizeCommandStatus',
    'commandDetail',
    'retryDelay',
    'matchesDevice',
    'setTimeout',
    'clearTimeout',
    'Date',
    script
  )(
    {
      getCommand: async (id, signal) => {
        const { data } = await getCommand(id, signal)
        return { data: { id, ...data } }
      }
    },
    commandLabels,
    normalizeCommandStatus,
    commandDetail,
    helpers.retryDelay,
    helpers.matchesDevice,
    (fn, delay) => {
      delays.push(delay)
      timers.push(fn)
      return timers.length
    },
    () => {},
    { now: () => now }
  )
  const instance = {
    ...definition.data(),
    commandId: 'one',
    credential: null,
    $emit: (...event) => events.push(event)
  }
  instance.start = definition.methods.start.bind(instance)
  return {
    instance,
    timers,
    delays,
    events,
    advance: (value) => {
      now = value
    },
    unmount: () => definition.beforeUnmount.call(instance)
  }
}

const flush = () => new Promise((resolve) => setImmediate(resolve))

test('simulated receipt is retained as simulation instead of physical confirmation', async () => {
  const state = tracker(async () => ({
    data: {
      status: 'executed',
      execution_mode: 'SIMULATED',
      execution_confirmed: true,
      simulation_confirmed: true,
      hardware_confirmed: false
    }
  }))
  state.instance.start()
  await flush()
  assert.equal(state.instance.status, 'executed')
  assert.equal(state.instance.executionMode, 'SIMULATED')
})

test('tracker observes pending then confirmed execution', async () => {
  let calls = 0
  const state = tracker(async () => ({
    data: ++calls === 1 ? { status: 'pending' } : { status: 'executed', hardware_confirmed: true }
  }))
  state.instance.start()
  await flush()
  assert.equal(state.instance.status, 'pending')
  await state.timers.shift()()
  assert.equal(state.instance.status, 'executed')
  assert.deepEqual(state.events, [['settled', 'executed']])
  assert.equal(state.timers.length, 0)
})

test('unmounted tracker ignores an in-flight response', async () => {
  let finish
  const state = tracker(
    () =>
      new Promise((resolve) => {
        finish = resolve
      })
  )
  state.instance.start()
  state.unmount()
  finish({ data: { status: 'executed', hardware_confirmed: true } })
  await flush()
  assert.equal(state.events.length, 0)
  assert.equal(state.timers.length, 0)
})

test('unreachable device status ends as unknown, never success or assumed expiry', async () => {
  const state = tracker(async () => {
    throw new Error('offline')
  })
  state.instance.start()
  await flush()
  state.advance(45001)
  await state.timers.shift()()
  assert.equal(state.instance.status, 'unknown')
  assert.deepEqual(state.events, [['settled', 'unknown']])
  assert.equal(state.timers.length, 0)
})

test('a mismatched command receipt cannot confirm this door action', async () => {
  const state = tracker(async () => ({
    data: { id: 'other', status: 'executed', hardware_confirmed: true }
  }))
  state.instance.start()
  await flush()
  state.advance(45001)
  await state.timers.shift()()
  assert.deepEqual(state.events, [['settled', 'unknown']])
})

test('replacing and unmounting a tracker abort outstanding reads', async () => {
  const signals = []
  const state = tracker(async (_, signal) => {
    signals.push(signal)
    return { data: { status: 'pending' } }
  })
  state.instance.start()
  state.instance.commandId = 'two'
  state.instance.start()
  state.unmount()
  await flush()
  assert.deepEqual(
    signals.map((signal) => signal.aborted),
    [true, true]
  )
  assert.equal(state.timers.length, 0)
})

test('malformed historical receipts cannot display successful execution', () => {
  assert.equal(helpers.commandDetail({ status: 'revoked', receipt_status: ['executed'] }), '')
  assert.equal(helpers.commandDetail({ status: 'failed', failure_reason: 'constructor' }), '')
})

test('polling respects the server retry delay and the observation deadline', async () => {
  let calls = 0
  const state = tracker(async () => {
    calls++
    throw { response: { status: 429, headers: { 'retry-after': '90' } } }
  })
  state.instance.start()
  await flush()
  assert.equal(state.delays[0], 45000)
  state.advance(45000)
  await state.timers.shift()()
  assert.equal(calls, 1)
  assert.equal(state.instance.status, 'unknown')
})
