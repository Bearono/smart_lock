// Run ONLY against tests/browser_fixture.py's disposable database.
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')
const { chromium } = require('playwright')
if (process.env.ISOLATED_BACKEND_FIXTURE !== '1') {
  throw new Error('Start the disposable backend fixture, then set ISOLATED_BACKEND_FIXTURE=1')
}
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:5173'
const artifacts = path.resolve(__dirname, '../../test-artifacts')
async function capture(page, name) {
  await fs.mkdir(artifacts, { recursive: true })
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({
    path: path.join(artifacts, `${name}.png`),
    fullPage: true,
    mask: [page.locator('.auth-qr, .secret-code, input[type="password"], #login-totp, #guest-code')]
  })
  assert.ok(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    `${name} must fit the viewport`
  )
}
function totp(secret) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  const bits = [...secret.toUpperCase()]
    .map((c) => alphabet.indexOf(c).toString(2).padStart(5, '0'))
    .join('')
  const bytes = []
  for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2))
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)))
  const hash = crypto.createHmac('sha1', Buffer.from(bytes)).update(counter).digest()
  const offset = hash[19] & 15
  return ((hash.readUInt32BE(offset) & 0x7fffffff) % 1000000).toString().padStart(6, '0')
}
let browser
async function run() {
  browser = await chromium.launch({
    headless: true,
    ...(process.env.BROWSER_CHANNEL ? { channel: process.env.BROWSER_CHANNEL } : {})
  })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(base)
  await page.getByLabel('用户名', { exact: true }).fill('qa_operator')
  await page.getByLabel('密码', { exact: true }).fill('local-qa-password')
  const prelogin = page.waitForResponse((response) => response.url().endsWith('/api/login/pre'))
  await page.getByRole('button', { name: '登录', exact: true }).click()
  const enrollment = await (await prelogin).json()
  assert.equal(enrollment.totp_bound, false, 'fixture must be newly created')
  assert.ok(enrollment.secret)
  await page.getByRole('button', { name: '完成绑定并登录' }).waitFor()
  await capture(page, 'enrollment-desktop')
  await page.setViewportSize({ width: 320, height: 640 })
  await capture(page, 'enrollment-320')
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.getByLabel('身份验证器验证码', { exact: true }).fill(totp(enrollment.secret))
  await page.getByRole('button', { name: '完成绑定并登录' }).click()
  await page.getByRole('heading', { name: '工作台', exact: true }).waitFor()
  assert.equal(await page.evaluate(() => localStorage.getItem('token')), null)
  assert.equal(await page.evaluate(() => document.cookie.includes('smartlock_access=')), false)
  assert.ok(
    (await page.context().cookies()).some(
      (cookie) => cookie.name === 'smartlock_access' && cookie.httpOnly
    )
  )
  await page.reload()
  await page.getByRole('heading', { name: '工作台', exact: true }).waitFor()
  await page.locator('a[href="/admin/alerts"] strong', { hasText: /^21$/ }).waitFor()
  await page.goto(base + '/admin/alerts')
  await page.getByRole('button', { name: '下一页' }).click()
  await page.getByText('共 21 条 · 第 2 / 2 页').waitFor()
  await page.getByRole('button', { name: '查看与处理' }).click()
  await page.getByText('无投递记录').waitFor()
  const dialog = page.getByRole('dialog', { name: '报警详情' })
  await dialog.evaluate((el) =>
    Promise.all(el.getAnimations().map((animation) => animation.finished))
  )
  const [resolution] = await Promise.all([
    page.waitForResponse(
      (res) => res.request().method() === 'PATCH' && res.url().includes('/api/alarms/')
    ),
    dialog.getByRole('button', { name: '标记已解决' }).click()
  ])
  assert.equal(resolution.status(), 200)
  await page.locator('tbody tr').nth(19).waitFor()
  assert.equal(await page.getByRole('button', { name: '下一页' }).count(), 0)
  await page.getByLabel('处理状态').selectOption('resolved')
  await page.getByText('验收报警 1', { exact: true }).waitFor()
  assert.equal(await page.locator('tbody tr').count(), 1)
  const context = await browser.newContext()
  const resident = await context.newPage()
  resident.on('pageerror', (error) => errors.push(error.message))
  await resident.goto(base)
  await resident.getByLabel('用户名', { exact: true }).fill('qa_resident')
  await resident.getByLabel('密码', { exact: true }).fill('local-qa-password')
  await resident.getByRole('button', { name: '登录', exact: true }).click()
  await resident.waitForURL('**/resident')
  await resident.goto(base)
  await resident.waitForURL('**/resident')
  await resident.getByText('已授权', { exact: true }).waitFor()
  assert.equal((await context.request.get(base + '/api/admin/users')).status(), 403)
  assert.equal(await resident.getByRole('button', { name: /开门|拍照|上锁/ }).count(), 0)
  await resident.goto(base + '/resident/profile')
  async function requestEnrollment() {
    await resident.getByRole('button', { name: '申请登记', exact: true }).click()
    await resident.getByText('已提交登记申请', { exact: true }).waitFor()
  }
  await requestEnrollment()
  await resident.getByRole('button', { name: '撤回申请' }).click()
  await resident.getByText('已撤回登记申请').waitFor()
  await requestEnrollment()
  await page.goto(base + '/admin')
  await page.getByRole('link', { name: /qa_resident/ }).click()
  await page.getByRole('button', { name: '退回申请' }).click()
  await page.getByText('已退回登记申请').waitFor()
  await resident.reload()
  await requestEnrollment()
  await page.reload()
  await page.getByRole('button', { name: '退回申请' }).waitFor()
  await page.getByRole('button', { name: '撤销权限' }).click()
  await page.getByRole('button', { name: '授予权限' }).nth(1).waitFor()
  await resident.goto(base + '/resident')
  await resident.getByText('未授权', { exact: true }).waitFor()
  await context.close()
  await page.getByRole('link', { name: '访客凭证', exact: true }).click()
  await page.getByRole('button', { name: '创建访客凭证' }).click()
  await page.getByRole('button', { name: '确认创建' }).click()
  const passCode = await page.locator('.secret-code').textContent()
  await page.getByRole('button', { name: '关闭', exact: true }).click()
  await page.getByText('未命名访客', { exact: true }).waitFor()
  await page.getByRole('button', { name: '撤销', exact: true }).click()
  await page.getByRole('button', { name: '确认撤销' }).click()
  await page.getByText('已撤销', { exact: true }).waitFor()
  await page.goto(base + '/guest')
  await page.getByLabel('访客凭证', { exact: true }).fill(passCode.trim())
  await page.getByRole('button', { name: '验证并申请开门' }).click()
  await page.locator('[role="alert"]').waitFor()
  await page.setViewportSize({ width: 320, height: 640 })
  await capture(page, 'guest-rejected-320')
  assert.equal(await page.locator('.command-status').count(), 0)
  assert.deepEqual(errors, [])
  console.log(
    'Real backend integration passed: admin MFA, alarm pagination and resolution, resident login, role isolation, enrollment request, withdrawal, decline and resubmission, access revocation and unnamed guest lifecycle.'
  )
  await browser.close()
}
run().catch(async (error) => {
  console.error(error)
  if (browser) await browser.close()
  process.exitCode = 1
})
