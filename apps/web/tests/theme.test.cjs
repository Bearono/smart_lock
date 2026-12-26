const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

function color(value, behind = [0, 0, 0]) {
  const alpha = value.length === 9 ? parseInt(value.slice(7), 16) / 255 : 1
  return [1, 3, 5].map(
    (offset, index) =>
      (alpha * parseInt(value.slice(offset, offset + 2), 16)) / 255 + (1 - alpha) * behind[index]
  )
}
function luminance(rgb) {
  return rgb
    .map((channel) => (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4))
    .reduce((sum, channel, index) => sum + channel * [0.2126, 0.7152, 0.0722][index], 0)
}
function ratio(a, b) {
  const values = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (values[0] + 0.05) / (values[1] + 0.05)
}
const css = fs.readFileSync(path.join(__dirname, '../src/shared/styles/tokens.css'), 'utf8')
const [light, dark] = css.split(":root[data-scheme='dark']")
function parse(section) {
  return Object.fromEntries(
    [...section.matchAll(/--([\w-]+):\s*([^;]+);/g)].map(([, name, value]) => [name, value])
  )
}
for (const [scheme, section] of [
  ['light', light],
  ['dark', dark]
]) {
  test(scheme + ' text, actions and glass contrast at all tint levels', () => {
    assert.ok(section)
    const tokens = { ...parse(light), ...parse(section) }
    function contrast(foreground, background, label) {
      const actual = ratio(color(tokens[foreground]), background)
      assert.ok(actual >= 4.5, label + ' contrast ' + actual.toFixed(2))
    }
    for (const action of ['action', 'action-hover']) {
      contrast(action, [1, 1, 1], action)
    }
    for (const background of ['canvas', 'surface', 'surface-subtle']) {
      for (const text of ['ink', 'muted', 'primary', 'placeholder']) {
        contrast(text, color(tokens[background]), text + ' on ' + background)
      }
    }
    contrast('primary', color(tokens['accent-soft']), 'accent text on tinted controls')
    contrast('ink', color(tokens['accent-line']), 'selected text')
    for (const state of ['success', 'warning', 'danger']) {
      contrast(state, color(tokens[state + '-fill']), state)
    }
    const minimum = Number(tokens['material-min-opacity'])
    const glass = tokens['glass-rgb'].split(/\s+/).map((x) => Number(x) / 255)
    assert.ok(minimum >= 0 && minimum <= 1)
    assert.equal(glass.length, 3)
    const behind = scheme === 'light' ? 0 : 1
    for (let tint = 0; tint <= 100; tint += 5) {
      const alpha = minimum + (tint / 100) * (1 - minimum)
      contrast(
        'ink',
        glass.map((c) => c * alpha + behind * (1 - alpha)),
        'toolbar ' + tint
      )
    }
    assert.notEqual(tokens.primary, tokens.success)
  })
}
