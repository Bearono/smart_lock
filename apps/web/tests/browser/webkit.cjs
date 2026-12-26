const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const path = require('node:path')
const { webkit } = require('playwright')
const artifacts = path.resolve(__dirname, '../../test-artifacts')
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:5173'

async function run() {
  await fs.mkdir(artifacts, { recursive: true })
  const browser = await webkit.launch()
  try {
    const page = await browser.newPage({ colorScheme: 'light', locale: 'zh-CN' })
    const errors = []
    page.on('pageerror', (error) => errors.push(error.message))
    await page.route('**/api/account/session', (route) => route.fulfill({ status: 401, json: {} }))
    const image = page.waitForResponse(
      (response) => response.url().includes('entryway') && response.ok()
    )
    await page.goto(base)
    await image
    const sheet = page.locator('.auth-main')
    await sheet.waitFor()
    for (const width of [1280, 1024, 390, 320]) {
      await page.setViewportSize({ width, height: width === 320 ? 540 : 844 })
      await page.waitForFunction(() => {
        const el = document.querySelector('.auth-main')
        const map = document.querySelector('feImage')
        return (
          Number(map?.getAttribute('width')) === el.offsetWidth &&
          map.hasAttribute('href') &&
          Math.abs(
            parseFloat(el.style.getPropertyValue('--room-left')) -
              el.getBoundingClientRect().left -
              el.clientLeft
          ) < 1
        )
      })
      const [backdrop, lens, overflow] = await sheet.evaluate((el) => [
        getComputedStyle(el).backdropFilter,
        getComputedStyle(el, '::before').filter,
        document.documentElement.scrollWidth > innerWidth
      ])
      assert.match(backdrop, /blur\(/)
      assert.doesNotMatch(backdrop, /url\(/)
      assert.match(lens, /url\(/)
      assert.equal(overflow, false)
      const bounds = await sheet.boundingBox()
      if (width >= 1024) {
        assert.ok(bounds.x >= width * 0.59, 'keep the entrance lock visible')
      } else {
        assert.ok(Math.abs(bounds.x * 2 + bounds.width - width) < 1, 'center the mobile form')
      }
      assert.equal(
        await sheet.evaluate(
          (el) =>
            getComputedStyle(el, '::before').backgroundImage ===
            getComputedStyle(document.querySelector('.home-backdrop'), '::before').backgroundImage
        ),
        true,
        'the lens and the backdrop must sample the same image'
      )
      if (width === 390) await page.screenshot({ path: path.join(artifacts, 'webkit-login.png') })
    }
    await page.getByRole('button', { name: '切换到深色' }).click()
    await page.getByRole('link', { name: '使用访客凭证' }).click()
    await page.locator('html[data-scheme="dark"] .guest-card').waitFor()
    await page.setViewportSize({ width: 1024, height: 768 })
    const guest = page.locator('.guest-card')
    assert.ok((await guest.boundingBox()).x >= 1024 * 0.59)
    await page.evaluate(() => {
      localStorage.setItem('smartlock.material-tint', '100')
      dispatchEvent(new StorageEvent('storage', { key: 'smartlock.material-tint' }))
    })
    await page.waitForFunction(
      () =>
        document.documentElement.dataset.material === 'opaque' &&
        !document.querySelector('feImage[href]')
    )
    assert.equal(await page.locator('.home-backdrop').isVisible(), false)
    const centered = await guest.boundingBox()
    assert.ok(Math.abs(centered.x * 2 + centered.width - 1024) < 1, 'center the opaque form')
    assert.deepEqual(errors, [])
    console.log('WebKit room refraction, blur, resized layouts and opaque mode passed.')
  } finally {
    await browser.close()
  }
}
run().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
