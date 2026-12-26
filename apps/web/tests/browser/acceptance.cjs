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
  enabled: true,
  is_online: true,
  last_update: new Date().toISOString()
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
    activating: false,
    enrolled: false,
    granted: true,
    online: true,
    fleet: false,
    lockedBinding: false,
    stage: 'waiting',
    preview: true,
    corruptFrame: false,
    freeze: false,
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
  let observed = ''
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
        pending_request: false,
        doors: state.empty
          ? []
          : [
              {
                ...door,
                granted: state.granted,
                enrolled: state.enrolled,
                request_ref: state.pending ? 'fixture-request' : null,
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
    if (p === '/api/device/status')
      return reply(
        state.empty
          ? []
          : state.fleet
            ? [
                { ...door, battery: 88 },
                {
                  ...door,
                  device_id: 'qa_east',
                  display_name: '东侧入口',
                  camera_status: 'OFFLINE',
                  execution_mode: 'PHYSICAL'
                },
                {
                  ...door,
                  device_id: 'qa_back',
                  display_name: '后门',
                  is_online: false,
                  last_update: new Date(Date.now() - 300000).toISOString()
                },
                {
                  ...door,
                  device_id: 'qa_west',
                  display_name: '西侧入口',
                  actuator_status: 'ERROR',
                  execution_mode: 'PHYSICAL'
                },
                {
                  ...door,
                  device_id: 'qa_garage',
                  display_name: '车库连廊',
                  is_online: false,
                  connection: 'NEVER_SEEN',
                  last_update: null
                },
                { ...door, device_id: 'qa_storage', display_name: '储藏间', enabled: false }
              ]
            : [{ ...door, is_online: state.online }]
      )
    if (p === '/api/admin/enrollments')
      return reply({
        items: state.empty
          ? []
          : [
              {
                user_id: 2,
                username: 'qa_resident',
                device_id: door.device_id,
                status: state.enrolled
                  ? 'completed'
                  : state.activating
                    ? 'activating'
                    : 'requested',
                resume_attempt: state.activating ? 'fixture-activation' : null,
                enrolled: state.enrolled
              }
            ]
      })
    if (p === '/api/admin/enrollments/start') {
      const body = req.postDataJSON()
      assert.equal(body.device_id, door.device_id)
      if (!state.activating) {
        assert.equal(body.resume_attempt, undefined)
        state.activating = true
        return reply(
          { msg: 'Camera enrollment was not confirmed; check the camera and retry' },
          503
        )
      }
      assert.equal(body.resume_attempt, 'fixture-activation')
      state.activating = false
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
      return reply({
        device_ids: state.granted ? [door.device_id] : [],
        has_locked_binding: state.lockedBinding
      })
    if (p === '/api/admin/users/2/devices/qa_front') {
      state.granted = req.postDataJSON().granted
      return reply({})
    }
    if (p === '/api/alarms' || p === '/api/mfa/guest/list') return reply([])
    if (p === '/api/lock/history') return reply({ data: [], total: 0 })
    if (state.hold && (p.endsWith('/preview') || p.endsWith('/demo'))) await state.hold
    if (p.endsWith('/demo')) {
      if (!state.freeze) observed = new Date().toISOString()
      return state.state
        ? reply({ ...door, stage: state.stage, observed_at: observed })
        : reply({}, 503)
    }
    if (p.endsWith('/preview'))
      return state.preview
        ? r.fulfill({
            status: 200,
            contentType: 'image/jpeg',
            headers: {
              'x-frame-sequence': String(state.freeze ? seq : ++seq),
              'x-captured-at': String(Date.now() / 1000)
            },
            body: state.corruptFrame
              ? Buffer.from([255, 216, 255, 217])
              : Buffer.from(jpeg, 'base64')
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
        operations: {
          devices_online: 2,
          devices_offline: 1,
          devices_clock_skew: 0,
          devices_never_seen: 1,
          devices_disabled: 1,
          alarms_pending: 10,
          alarms_unacknowledged: 9,
          oldest_pending_alarm_age_seconds: 350,
          commands_pending: 2,
          commands_overdue: 1,
          receipts_5m: 12,
          receipt_errors_5m: 2,
          max_receipt_delay_5m_seconds: 3.54,
          mail_ready: 4,
          mail_sending: 2,
          mail_delayed: 0,
          mail_abandoned: 1,
          mail_failed: 2,
          media_assets: 28
        },
        limitations: [],
        verification: null,
        verification_status: 'missing'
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
    await page.getByLabel('身份验证器验证码', { exact: true }).waitFor()
    await page.reload()
    await page.getByText('上次身份验证已中断，请重新输入账号密码。').waitFor()
    await page.getByLabel('用户名', { exact: true }).fill('qa_operator')
    await page.getByLabel('密码', { exact: true }).fill('fixture-password')
    await page.getByRole('button', { name: '登录', exact: true }).click()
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
      await page.locator('.app-layout').waitFor()
      assert.match(
        await page
          .locator('.home-backdrop')
          .evaluate((el) => getComputedStyle(el, '::before').backgroundImage),
        /living-room/
      )
      await page.goto(base)
      await page.waitForURL('**/' + (role === 'admin' ? 'admin' : 'resident'))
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
        await page.getByRole('button', { name: '撤回申请' }).waitFor()
        assert.equal(await page.getByRole('button', { name: '申请登记' }).count(), 0)
      } else {
        await page.goto(base + '/resident')
        await page.waitForURL('**/admin')
        await page.getByRole('link', { name: /qa_resident/ }).click()
        await page.getByRole('heading', { name: '现场人脸登记' }).waitFor()
        assert.equal(
          await page.getByRole('button', { name: '解除该用户的设备认证锁定' }).count(),
          0
        )
        await page.getByRole('button', { name: '确认身份并开始采集' }).click()
        const resume = page.getByRole('button', { name: '重新确认激活' })
        await resume.waitFor()
        assert.ok(await page.getByRole('button', { name: '关联设备已有模板' }).isDisabled())
        await resume.click()
        await page.getByText('人脸登记已完成').waitFor()
        await page.getByRole('button', { name: '撤销权限' }).click()
        await page.getByRole('button', { name: '授予权限' }).waitFor()
        await page.goto(base + '/admin/devices')
        state.online = false
        await page.getByRole('button', { name: '刷新', exact: true }).click()
        await page.getByText('设备离线', { exact: true }).waitFor()
        assert.equal(await page.getByText('未知', { exact: true }).count(), 3)
        assert.equal(await page.getByText('已锁', { exact: true }).count(), 0)
        await page.getByRole('button', { name: /需关注 1/ }).click()
        await page.getByText('设备离线', { exact: true }).waitFor()
        await page.getByRole('button', { name: /在线 0/ }).click()
        await page.getByText('未找到匹配的设备').waitFor()
        await page.getByRole('button', { name: '清除筛选' }).click()
        state.online = true
        await page.getByRole('button', { name: '刷新', exact: true }).click()
        await page.getByText('设备在线', { exact: true }).waitFor()
        await page.getByRole('button', { name: '最近通行' }).click()
        await page.getByRole('dialog').getByText('模拟锁已解锁').waitFor()
        await page.goto(base + '/admin/demo')
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
        await page.locator('.live-lock[data-bolt="LOCKED"]').waitFor()
        state.freeze = true
        await page.getByText('实时画面已中断').waitFor({ timeout: 6000 })
        await page.getByText('设备反馈已中断').waitFor({ timeout: 6000 })
        assert.equal(await page.locator('.live-frame img').count(), 0)
        assert.equal(await page.locator('.live-lock').getAttribute('data-bolt'), 'UNKNOWN')
        state.freeze = false
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
        await page.locator('.live-lock[data-bolt="LOCKED"]').waitFor()
        let release
        state.hold = new Promise((resolve) => {
          release = resolve
        })
        try {
          await Promise.all([
            page.getByText('实时画面已中断').waitFor({ timeout: 5000 }),
            page.getByText('设备反馈已中断').waitFor({ timeout: 5000 })
          ])
          assert.equal(await page.locator('.live-frame img').count(), 0)
          assert.equal(await page.locator('.live-lock').getAttribute('data-bolt'), 'UNKNOWN')
        } finally {
          state.hold = null
          release()
        }
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
        await page.locator('.live-lock[data-bolt="LOCKED"]').waitFor()
        state.corruptFrame = true
        await page.getByText('实时画面已中断').waitFor()
        assert.equal(await page.locator('.live-lock').getAttribute('data-bolt'), 'LOCKED')
        state.corruptFrame = false
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
        state.preview = false
        state.state = false
        await page.getByText('实时画面已中断').waitFor()
        await page.locator('.live-lock[data-bolt="UNKNOWN"]').waitFor()
        assert.equal(await page.locator('.live-frame img').count(), 0)
        state.preview = true
        state.state = true
        state.stage = 'awaiting_departure'
        await page.getByText('请离开画面一秒后重新入镜').waitFor()
        state.stage = 'waiting'
        await page.getByRole('img', { name: '门口实时画面' }).waitFor()
      }
      for (const width of [320, 390, 768, 1280, 1440]) {
        for (const route of routes) {
          await view(page, route, width)
          if (route === '/admin/devices')
            await page.getByText('设备在线', { exact: true }).waitFor()
          if (route === '/admin/residents')
            assert.equal(await page.getByRole('columnheader').count(), 4)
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
      if (role === 'admin') {
        state.fleet = true
        await view(page, '/admin/devices', 1440)
        await page.getByRole('button', { name: /需关注 4/ }).waitFor()
        await page
          .getByRole('paragraph')
          .filter({ hasText: /^相机离线$/ })
          .waitFor()
        await page
          .getByRole('paragraph')
          .filter({ hasText: /^执行器异常$/ })
          .waitFor()
        await page.screenshot({ path: path.join(artifacts, 'device-fleet.png') })
        await page.getByRole('button', { name: /需关注 4/ }).click()
        assert.equal(await page.locator('.device-card').count(), 4)
        await page.getByRole('searchbox').fill('车库')
        await page.getByText('等待首次上报').waitFor()
        assert.equal(await page.locator('.device-card').count(), 1)
        await page.getByRole('searchbox').fill('')
        await page.setViewportSize({ width: 390, height: 800 })
        await page.locator('.home-navigation[data-glass]').waitFor()
        assert.equal(await page.locator('.home-sidebar[data-glass]').count(), 0)
        await page.evaluate(() => window.scrollTo(0, 304))
        await page.locator('[data-scrolled] .home-header[data-glass]').waitFor()
        assert.equal(await page.locator('.topbar-actions[data-glass]').count(), 0)
        await page.getByRole('button', { name: '切换到深色' }).click()
        await page.locator('html[data-scheme="dark"]').waitFor()
        await page.screenshot({ path: path.join(artifacts, 'device-fleet-night.png') })
        const dock = page.getByRole('navigation', { name: '主要导航' })
        const position = async (name) => {
          const box = await dock.getByRole('link', { name, exact: true }).boundingBox()
          return [box.x + box.width / 2, box.y + box.height / 2]
        }
        const origin = await position('设备')
        const destination = await position('工作台')
        await page.mouse.move(...origin)
        await page.mouse.down()
        await page.mouse.move(...destination, { steps: 8 })
        await page.locator('.home-navigation[data-dragging]').waitFor()
        await page.mouse.up()
        await page.waitForURL('**/admin')
        await page.locator('.topbar-actions[data-glass]').waitFor()
        await page.getByRole('button', { name: '切换到浅色' }).click()
        await page.setViewportSize({ width: 1280, height: 800 })
        await page.locator('.home-sidebar[data-glass]').waitFor()
        assert.equal(await page.locator('.home-navigation[data-glass]').count(), 0)
        await page.locator('.overview-grid a[href*="/admin/demo?device="]').first().click()
        await page.waitForURL('**/admin/demo?device=*')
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
