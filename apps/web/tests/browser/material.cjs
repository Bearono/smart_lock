/* Isolated visual/interaction acceptance. No sign-in or business data writes. */
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const path = require('node:path')
const { chromium } = require('playwright')
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:5173'
function waitForPress(page, selector, upperBound) {
  return page.waitForFunction(
    ({ selector, upperBound }) => {
      const scale = parseFloat(
        document.querySelector(selector)?.style.getPropertyValue('--press-scale')
      )
      return scale > 0.8 && scale < upperBound
    },
    { selector, upperBound }
  )
}
async function run() {
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.BROWSER_CHANNEL ? { channel: process.env.BROWSER_CHANNEL } : {})
  })
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
    const errors = []
    page.on('pageerror', (error) => errors.push(error.message))
    await page.addInitScript(() => {
      window.__materialFrames = 0
      window.__textures = 0
      const encode = HTMLCanvasElement.prototype.toDataURL
      HTMLCanvasElement.prototype.toDataURL = function (...args) {
        window.__textures++
        return encode.apply(this, args)
      }
      window.__nativeFrame = window.requestAnimationFrame.bind(window)
      window.requestAnimationFrame = (callback) => {
        window.__materialFrames++
        return window.__nativeFrame(callback)
      }
    })
    const artifacts = path.resolve(__dirname, '../../test-artifacts')
    await fs.mkdir(artifacts, { recursive: true })
    await page.goto(base)
    const button = page.getByRole('button', { name: '登录', exact: true })
    await button.waitFor()
    await page.locator('.auth-main .brand-mark').evaluate((icon) => icon.decode())
    await page.waitForFunction(() =>
      document
        .querySelector('[data-glass]')
        ?.style.getPropertyValue('--glass-filter')
        .includes('url(')
    )
    const optical = await page
      .locator('[data-glass]')
      .first()
      .evaluate((element) => ({
        filter: getComputedStyle(element).backdropFilter,
        image: document.querySelector('feImage')?.getAttribute('href')
      }))
    assert.match(optical.filter, /url\(/)
    assert.ok(optical.image.startsWith('data:image/png;'))
    await page.waitForFunction(() => {
      const map = document
        .querySelector('.auth-main')
        ?.style.getPropertyValue('--glass-filter')
        .match(/#([^"]+)/)
      if (!map) return false
      const image = document.getElementById(map[1]).querySelector('feImage')
      const sheet = document.querySelector('.auth-main')
      return (
        Number(image.getAttribute('width')) === sheet.offsetWidth &&
        Number(image.getAttribute('height')) === sheet.offsetHeight
      )
    })
    // Capture the default appearance before synthetic invalid submits open
    // the browser's native validation panel or tests change the tint.
    await page.screenshot({ path: path.join(artifacts, 'glass-login-desktop.png') })
    await page.emulateMedia({ colorScheme: 'dark' })
    await page.getByRole('button', { name: '切换到浅色' }).click()
    await page.waitForSelector('html[data-scheme="light"]')
    await page.emulateMedia({ colorScheme: 'light' })
    const beforeTint = await page.evaluate(() => window.__textures)
    await page.evaluate(async () => {
      for (const tint of ['38', '42', '52', '64']) {
        localStorage.setItem('smartlock.material-tint', tint)
        dispatchEvent(new StorageEvent('storage', { key: 'smartlock.material-tint' }))
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))
      }
    })
    assert.equal(await page.evaluate(() => window.__textures), beforeTint)
    const loginLenses = await page.locator('filter[id^="smartlock-lens-"]').count()
    const refraction = () =>
      button.evaluate((element) => {
        const id = element.style.getPropertyValue('--glass-filter').match(/#([^\"]+)/)[1]
        return Number(
          document.getElementById(id).querySelector('feDisplacementMap').getAttribute('scale')
        )
      })
    const restingRefraction = await refraction()
    const box = await button.boundingBox()
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
    await page.mouse.down()
    await waitForPress(page, '.form-section .button', 0.98)
    assert.ok(
      (await refraction()) > restingRefraction,
      'press changes the live background refraction'
    )
    assert.ok(
      await button.evaluate(
        (element) => Number(element.style.getPropertyValue('--press-width')) > 1
      ),
      'compression expands the control horizontally'
    )
    const samples = page.evaluate(
      () =>
        new Promise((resolve) => {
          const values = []
          function collect() {
            values.push(
              Number(
                document
                  .querySelector('.form-section .button')
                  ?.style.getPropertyValue('--press-scale')
              ) || 1
            )
            if (values.length < 90) window.__nativeFrame(collect)
            else resolve(values)
          }
          window.__nativeFrame(collect)
        })
    )
    await page.mouse.up()
    const values = await samples
    assert.ok(Math.max(...values) > 1.001, 'real browser release overshoots')
    assert.ok(Math.abs(values.at(-1) - 1) < 0.001, 'spring returns to rest')
    await page.waitForFunction(
      () =>
        !document.querySelector('.form-section .button')?.style.getPropertyValue('--press-scale')
    )
    assert.equal(await refraction(), restingRefraction, 'refraction returns to rest')
    await page
      .evaluate(
        () =>
          new Promise((resolve) => {
            const before = window.__materialFrames
            let frames = 0
            function wait() {
              if (++frames < 30) window.__nativeFrame(wait)
              else resolve(before === window.__materialFrames)
            }
            window.__nativeFrame(wait)
          })
      )
      .then((idle) => assert.ok(idle, 'no permanent idle animation loop'))
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.mouse.down()
    assert.equal(await button.evaluate((element) => getComputedStyle(element).transform), 'none')
    await page.mouse.up()
    await page.emulateMedia({ forcedColors: 'active' })
    assert.equal(
      await page
        .locator('[data-glass]')
        .first()
        .evaluate((element) => getComputedStyle(element).backdropFilter),
      'none'
    )
    await page.emulateMedia({ forcedColors: 'none', reducedMotion: 'no-preference' })
    await page.emulateMedia({ contrast: 'more' })
    assert.equal(
      await page.evaluate(() => {
        const dialog = document.createElement('dialog')
        dialog.className = 'app-dialog'
        document.body.append(dialog)
        dialog.showModal()
        const filter = getComputedStyle(dialog, '::backdrop').backdropFilter
        dialog.remove()
        return filter
      }),
      'none'
    )
    assert.equal(
      await page
        .locator('[data-glass]')
        .first()
        .evaluate((element) => getComputedStyle(element).backdropFilter),
      'none'
    )
    await page.waitForFunction(() => !document.querySelector('feImage')?.hasAttribute('href'))
    await page.emulateMedia({ contrast: 'no-preference' })
    await page.waitForFunction(() =>
      document.querySelector('feImage')?.getAttribute('href')?.startsWith('data:image/png;')
    )
    const filters = page.locator('filter[id^="smartlock-lens-"]')
    for (let index = 0; index < 3; index++) {
      const oldIds = await filters.evaluateAll((els) => els.map((el) => el.id))
      await page.getByRole('link', { name: '使用访客凭证' }).click()
      const back = page.getByRole('link', { name: '返回账户登录' })
      await back.waitFor()
      assert.equal(await filters.count(), await page.locator('[data-glass]').count())
      assert.ok(
        await filters.evaluateAll((els, ids) => els.every((el) => !ids.includes(el.id)), oldIds)
      )
      await back.click()
      await button.waitFor()
      assert.equal(await filters.count(), loginLenses)
    }
    await page.evaluate(() => {
      localStorage.removeItem('smartlock.material-tint')
      dispatchEvent(new StorageEvent('storage', { key: 'smartlock.material-tint' }))
    })
    await page.setViewportSize({ width: 390, height: 844 })
    await page.waitForFunction(() => {
      const el = document.querySelector('.auth-main')
      const id = el.style.getPropertyValue('--glass-filter').match(/#([^"]+)/)?.[1]
      return (
        id &&
        Number(document.getElementById(id).querySelector('feImage').getAttribute('width')) ===
          el.offsetWidth
      )
    })
    await page.screenshot({ path: path.join(artifacts, 'glass-login-mobile.png') })
    await page.getByRole('button', { name: '切换到深色' }).click()
    await page.reload()
    await page.waitForSelector('html[data-scheme="dark"] .auth-main[style*="--glass-filter"]')
    await page.getByRole('button', { name: '切换到浅色' }).waitFor()
    await page.screenshot({ path: path.resolve(__dirname, '../../test-artifacts/glass-night.png') })
    await page.getByRole('button', { name: '切换到浅色' }).click()
    await page.setViewportSize({ width: 1440, height: 960 })
    const register = page.getByRole('button', { name: '创建账户', exact: true })
    const edge = await register.boundingBox()
    await page.mouse.move(edge.x + 2, edge.y + edge.height / 2)
    await page.mouse.down()
    await waitForPress(page, '.auth-links button', 0.97)
    await page.mouse.up()
    await page.getByRole('heading', { name: '创建账户', exact: true }).waitFor()
    await page.goto(base)
    await button.focus()
    await page.keyboard.down('Enter')
    await waitForPress(page, '.form-section .button', 0.99)
    await page.keyboard.up('Enter')
    await page.waitForFunction(
      () =>
        !document.querySelector('.form-section .button')?.style.getPropertyValue('--press-scale')
    )
    assert.deepEqual(errors, [])
    const report = {
      passed: true,
      checks: [
        'pixel-sized SVG backdrop lens',
        'system and persistent manual color schemes',
        'pressed scale',
        'horizontal deformation and dynamic refraction',
        'spring overshoot and settling',
        'no idle animation loop',
        'reduced motion',
        'forced colors',
        'increased contrast disables and restores optical resources',
        'route resource disposal',
        'stable edge hit target',
        'keyboard press and release'
      ],
      minScale: Math.min(...values),
      maxScale: Math.max(...values)
    }
    const output = process.env.MATERIAL_REPORT
    if (output) await fs.writeFile(output, JSON.stringify(report, null, 2))
    console.log(JSON.stringify(report))
  } finally {
    await browser.close()
  }
}
run().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
