/* Each browser context intercepts all API traffic with its own in-memory fixture. */
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs/promises')
const { chromium } = require('playwright')
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:5173'
const artifacts = path.resolve(__dirname, '../../test-artifacts')
const door = {
  device_id: 'qa_front',
  display_name: '正门',
  reported_status: 'LOCKED',
  camera_status: 'ONLINE',
  actuator_status: 'AVAILABLE',
  execution_mode: 'SIMULATED',
  is_online: true,
  last_update: '2026-11-10T12:00:00Z'
}
const entry = {
  device_id: door.device_id,
  username: 'qa_resident',
  time: '2026-11-10T12:00:00Z',
  attempt_id: 'test-entry',
  status: 'executed',
  execution_mode: 'SIMULATED'
}
async function fixture(page, role) {
  const state = {
    session: false,
    pending: false,
    enrolled: false,
    granted: true,
    preview: true,
    state: true,
    empty: false,
    post: [],
    errors: []
  }
  const account = { role, username: role === 'admin' ? 'qa_operator' : 'qa_resident' }
  const jpeg = await page.evaluate(() => {
    const c = document.createElement('canvas')
    c.width = 640
    c.height = 480
    const ctx = c.getContext('2d')
    ctx.fillStyle = '#243749'
    ctx.fillRect(0, 0, 640, 480)
    ctx.fillStyle = '#fff'
    ctx.font = '32px sans-serif'
    ctx.fillText('隔离测试画面', 220, 245)
    return c.toDataURL('image/jpeg').split(',')[1]
  })
  let seq = 0
  await page.route('**/api/**', async (r) => {
    const req = r.request(),
      p = new URL(req.url()).pathname
    if (!p.startsWith('/api/')) return r.continue()
    const reply = (data, status = 200) => r.fulfill({ status, json: data })
    if (req.method() !== 'GET') state.post.push(p)
    if (p === '/api/login/pre') {
      assert.equal(req.headers()['x-smartlock-session'], 'browser')
      if (role === 'admin') return reply({ role, pre_token: 'temp', totp_bound: true })
      state.session = true
      return reply({ ...account, authenticated: true })
    }
    if (p === '/api/login/mfa/verify') {
      assert.equal(role, 'admin')
      state.session = true
      return reply(account)
    }
    if (p === '/api/logout') {
      state.session = false
      return reply({})
    }
    if (!state.session) return reply({ msg: 'Login required' }, 401)
    if (p === '/api/account/session') return reply(account)
    if (role === 'user' && !p.startsWith('/api/resident/') && p !== '/api/account/password') {
      state.errors.push(p)
      return reply({}, 403)
    }
    if (p === '/api/resident/overview')
      return reply({
        pending_request: state.pending,
        doors: state.empty
          ? []
          : [
              {
                ...door,
                granted: state.granted,
                enrolled: state.enrolled,
                enrollment_status: state.pending ? 'requested' : 'none'
              }
            ]
      })
    if (p === '/api/resident/enrollments') {
      state.pending = true
      return reply({})
    }
    if (['/api/resident/entries', '/api/admin/entries'].includes(p))
      return reply({
        items: state.empty ? [] : [entry],
        page: 1,
        total: state.empty ? 0 : 1,
        per_page: 20
      })
    if (p === '/api/device/status') return reply(state.empty ? [] : [door])
    if (p === '/api/admin/enrollments')
      return reply({
        items: state.empty
          ? []
          : [
              {
                user_id: 2,
                username: 'qa_resident',
                device_id: null,
                status: state.enrolled ? 'completed' : 'requested',
                enrolled: state.enrolled
              }
            ]
      })
    if (p === '/api/admin/enrollments/start') {
      state.enrolled = true
      return reply({ status: 'completed' })
    }
    if (p === '/api/admin/users')
      return reply(
        state.empty
          ? []
          : [
              {
                id: 2,
                role: 'user',
                username: 'qa_resident',
                status: 'approved',
                created_at: '2026-11-10T12:00:00Z'
              }
            ]
      )
    if (p === '/api/admin/users/2/devices')
      return reply({ device_ids: state.granted ? [door.device_id] : [] })
    if (p === '/api/admin/users/2/devices/qa_front') {
      state.granted = req.postDataJSON().granted
      return reply({})
    }
    if (p === '/api/alarms' || p === '/api/mfa/guest/list') return reply([])
    if (p === '/api/lock/history') return reply({ data: [], total: 0 })
    if (p.endsWith('/demo'))
      return state.state
        ? reply({ ...door, stage: 'waiting', observed_at: new Date().toISOString() })
        : reply({}, 503)
    if (p.endsWith('/preview'))
      return state.preview
        ? r.fulfill({
            status: 200,
            contentType: 'image/jpeg',
            headers: {
              'x-frame-sequence': String(++seq),
              'x-captured-at': String(Date.now() / 1000)
            },
            body: Buffer.from(jpeg, 'base64')
          })
        : reply({}, 503)
    if (p === '/api/admin/security/evidence')
      return reply({
        observed_at: door.last_update,
        protocol: {
          version: 'v3',
          handshake: 'SPAKE2',
          envelope: 'AES',
          legacy_upload_enabled: false
        },
        controls: [],
        storage: { sessions: 1, receipts: 1, commands: 1 },
        limitations: [],
        verification: null
      })
    state.errors.push(p)
    return reply({ msg: 'Unexpected fixture route' }, 500)
  })
  page.on('pageerror', (e) => state.errors.push(String(e)))
  return state
}
async function login(page, role) {
  await page.goto(base)
  await page
    .getByLabel('用户名', { exact: true })
    .fill(role === 'admin' ? 'qa_operator' : 'qa_resident')
  await page.getByLabel('密码', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  if (role === 'admin') {
    await page.getByLabel('身份验证器验证码', { exact: true }).fill('123456')
    await page.getByRole('button', { name: '确认登录' }).click()
  }
  await page.waitForURL('**/' + (role === 'admin' ? 'admin' : 'resident'))
}
async function view(page, route, width) {
  await page.setViewportSize({ width, height: width < 500 ? 800 : 940 })
  await page.goto(base + route)
  await page.locator('h1').waitFor()
  await page.evaluate(() => document.fonts.ready)
  assert.equal(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    true,
    route + ' overflow at ' + width
  )
}
async function run() {
  await fs.mkdir(artifacts, { recursive: true })
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.BROWSER_CHANNEL ? { channel: process.env.BROWSER_CHANNEL } : {})
  })
  try {
    for (const role of ['user', 'admin']) {
      const context = await browser.newContext({ locale: 'zh-CN' }),
        page = await context.newPage()
      const state = await fixture(page, role)
      await login(page, role)
      const routes =
        role === 'admin'
          ? [
              '/admin',
              '/admin/residents',
              '/admin/devices',
              '/admin/events',
              '/admin/guests',
              '/admin/demo',
              '/admin/profile',
              '/admin/alerts',
              '/admin/evidence'
            ]
          : ['/resident', '/resident/records', '/resident/profile']
      if (role === 'user') {
        await page.getByText('已授权', { exact: true }).waitFor()
        assert.equal(await page.getByRole('button', { name: /开门|上锁|拍照/ }).count(), 0)
        await page.goto(base + '/admin/demo')
        await page.waitForURL('**/resident')
        await page.goto(base + '/resident/profile')
        await page.getByRole('button', { name: '申请登记', exact: true }).click()
        await page.getByText('已提交登记申请', { exact: true }).waitFor()
      } else {
        await page.goto(base + '/resident')
        await page.waitForURL('**/admin')
        await page.getByRole('link', { name: /qa_resident/ }).click()
        await page.getByRole('heading', { name: '现场人脸登记' }).waitFor()
        await page.getByRole('button', { name: '确认身份并开始采集' }).click()
        await page.getByText('现场采集请求已处理').waitFor()
        await page.getByRole('button', { name: '撤销权限' }).click()
        await page.getByRole('button', { name: '授予权限' }).waitFor()
        await page.goto(base + '/admin/devices')
        await page.getByRole('button', { name: '最近通行' }).click()
        await page.getByRole('dialog').getByText('模拟锁已解锁').waitFor()
        await page.goto(base + '/admin/demo')
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
        await page.locator('.live-lock[data-bolt="LOCKED"]').waitFor()
        state.preview = false
        state.state = false
        await page.getByText('实时画面已中断').waitFor()
        await page.locator('.live-lock[data-bolt="UNKNOWN"]').waitFor()
        assert.equal(await page.locator('.live-frame img').count(), 0)
        state.preview = true
        state.state = true
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
      }
      for (const width of [320, 390, 768, 1280, 1440]) {
        for (const route of routes) {
          await view(page, route, width)
          if (route === '/admin/demo') {
            await page.getByRole('img', { name: '门口实时画面' }).waitFor()
            if (width === 390 || width === 1440) {
              await page.getByRole('button', { name: '全屏', exact: true }).click()
              await page.locator('.live-workspace:fullscreen').waitFor()
              await page.screenshot({
                path: path.join(artifacts, 'demo-fullscreen-' + width + '.png')
              })
              await page.getByRole('button', { name: '退出全屏', exact: true }).click()
            }
          }
          if (width === 390 || width === 1440)
            await page.screenshot({
              path: path.join(
                artifacts,
                route.slice(1).replaceAll('/', '-') + '-' + width + '.png'
              ),
              fullPage: true
            })
        }
      }
      state.empty = true
      await view(page, routes[0], 320)
      await page.goto(base + '/dashboard/security')
      await page.waitForURL('**/' + (role === 'admin' ? 'admin' : 'resident') + '/profile')
      await page.getByRole('button', { name: '退出登录' }).click()
      await page.waitForURL(base + '/')
      assert.deepEqual(state.errors, [])
      assert.ok(
        !state.post.some(
          (p) => p.includes('open-door') || p === '/api/lock/control' || p === '/api/video/capture'
        )
      )
      await context.close()
    }
    console.log(
      'Role workspaces, enrollment, revocation, read-only demo/offline recovery and five viewport sizes passed (isolated fixtures).'
    )
  } finally {
    await browser.close()
  }
}
run().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
