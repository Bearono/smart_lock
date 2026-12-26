import type { App, ObjectDirective } from 'vue'
import { lensMap } from './optics.js'
import { installFeedback } from './interaction.ts'
import { installAppearance } from './appearance.ts'

let sequence = 0
const dispose = new WeakMap<HTMLElement, () => void>()
const svgNS = 'http://www.w3.org/2000/svg'

type GlassFinish = 'clear' | 'regular' | 'sheet' | 'sidebar'
const finishes = {
  clear: { diffusion: 3, refraction: 24 },
  regular: { diffusion: 13, refraction: 34 },
  sidebar: { diffusion: 24, refraction: 38 },
  sheet: { diffusion: 17, refraction: 62 }
}

function opticalLayer(element: HTMLElement, finish: GlassFinish) {
  element.dataset.glass = finish
  // WebKit accepts url() in CSS.supports but skips the SVG backdrop pass.
  // Retain native blur there and refract only our own room on a separate layer.
  const webkit = CSS.supports('-webkit-backdrop-filter', 'blur(1px)')
  const live =
    CSS.supports('backdrop-filter', 'url("#glass-test")') &&
    !webkit &&
    !CSS.supports('-moz-appearance', 'none')
  const room =
    !live &&
    element.hasAttribute('data-room') &&
    CSS.supports('filter', 'url("#glass-test")') &&
    CSS.supports('backdrop-filter', 'blur(1px)')
  const property = room ? '--room-lens' : '--glass-filter'
  if (!live && !room) return () => element.removeAttribute('data-glass')
  const id = `smartlock-lens-${++sequence}`
  const svg = document.createElementNS(svgNS, 'svg')
  svg.setAttribute('width', '0')
  svg.setAttribute('height', '0')
  svg.setAttribute('aria-hidden', 'true')
  svg.style.position = 'absolute'
  svg.style.pointerEvents = 'none'
  const defs = document.createElementNS(svgNS, 'defs')
  const filter = document.createElementNS(svgNS, 'filter')
  for (const [key, value] of Object.entries({
    id,
    filterUnits: room ? 'objectBoundingBox' : 'userSpaceOnUse',
    primitiveUnits: 'userSpaceOnUse',
    'color-interpolation-filters': 'sRGB'
  }))
    filter.setAttribute(key, value)
  const blur = document.createElementNS(svgNS, 'feGaussianBlur')
  blur.setAttribute('in', 'SourceGraphic')
  blur.setAttribute('stdDeviation', String(finishes[finish].diffusion))
  blur.setAttribute('edgeMode', 'duplicate')
  blur.setAttribute('result', 'soft')
  const map = document.createElementNS(svgNS, 'feImage')
  for (const [key, value] of Object.entries({
    x: '0',
    y: '0',
    preserveAspectRatio: 'none',
    result: 'normal'
  }))
    map.setAttribute(key, value)
  // Use the blue channel for a sharper, curved lip. Only the central body
  // receives full diffusion. Text and icons are painted above the filter.
  const mask = document.createElementNS(svgNS, 'feColorMatrix')
  mask.setAttribute('in', 'normal')
  mask.setAttribute('values', '0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 1 0 0')
  mask.setAttribute('result', 'edge')
  const rim = document.createElementNS(svgNS, 'feComposite')
  rim.setAttribute('in', 'refracted')
  rim.setAttribute('in2', 'edge')
  rim.setAttribute('operator', 'in')
  rim.setAttribute('result', 'rim')
  const body = document.createElementNS(svgNS, 'feComposite')
  body.setAttribute('in', 'rim')
  body.setAttribute('in2', 'soft')
  body.setAttribute('operator', 'over')
  const lens = document.createElementNS(svgNS, 'feDisplacementMap')
  // A foreground image ends at its clip. Bend inwards to stay within its bounds.
  const refraction = finishes[finish].refraction * (room ? -1 : 1)
  for (const [key, value] of Object.entries({
    in: 'SourceGraphic',
    result: 'refracted',
    in2: 'normal',
    scale: String(refraction),
    xChannelSelector: 'R',
    yChannelSelector: 'G'
  }))
    lens.setAttribute(key, value)
  filter.append(blur, map, mask, lens, rim, body)
  defs.append(filter)
  svg.append(defs)
  document.body.append(svg)
  let frame = 0
  let lastSize = ''
  const opaque = matchMedia(
    '(prefers-reduced-transparency: reduce), (prefers-contrast: more), (forced-colors: active)'
  )
  const deform = (event: Event) => {
    if (opaque.matches || document.documentElement.dataset.material === 'opaque') return
    const compression = Math.max(-0.045, Math.min(0.1, Number((event as CustomEvent).detail) || 0))
    lens.setAttribute('scale', String(refraction * (1 + compression * 5)))
  }
  element.addEventListener('glass-deform', deform)
  function update() {
    frame = 0
    lens.setAttribute('scale', String(refraction))
    if (opaque.matches || document.documentElement.dataset.material === 'opaque') {
      map.removeAttribute('href')
      element.style.removeProperty(property)
      lastSize = ''
      return
    }
    const width = element.offsetWidth,
      height = element.offsetHeight
    if (width < 1 || height < 1) return
    const radius = parseFloat(getComputedStyle(element).borderTopLeftRadius) || 1
    if (room) {
      const bounds = element.getBoundingClientRect()
      const left = bounds.left + element.clientLeft,
        top = bounds.top + element.clientTop
      element.style.setProperty('--room-left', `${left}px`)
      element.style.setProperty('--room-top', `${top}px`)
      // WebKit resolves feImage coordinates against the containing page.
      if (webkit) {
        map.setAttribute('x', String(left + window.scrollX))
        map.setAttribute('y', String(top + window.scrollY))
      }
    }
    const size = `${Math.round(width)}:${Math.round(height)}:${radius}`
    if (size === lastSize) return
    lastSize = size
    // Percentages on feImage resolve against the zero-size SVG in Chromium.
    // Explicit dimensions keep the neutral center centered at every size.
    if (!room) {
      const padding = refraction + 2
      filter.setAttribute('x', String(-padding))
      filter.setAttribute('y', String(-padding))
      filter.setAttribute('width', String(width + padding * 2))
      filter.setAttribute('height', String(height + padding * 2))
    }
    map.setAttribute('width', String(width))
    map.setAttribute('height', String(height))
    const field = lensMap(width, height, radius, finish === 'sidebar' ? 21 : undefined)
    const canvas = document.createElement('canvas')
    canvas.width = field.width
    canvas.height = field.height
    const context = canvas.getContext('2d')
    if (!context) return
    context.putImageData(new ImageData(field.pixels, field.width, field.height), 0, 0)
    map.setAttribute('href', canvas.toDataURL())
    element.style.setProperty(property, `url("#${id}") saturate(1.25)`)
  }
  const observer = new ResizeObserver(() => {
    if (!frame) frame = requestAnimationFrame(update)
  })
  observer.observe(element)
  const preferenceChanged = () => {
    if (!frame) frame = requestAnimationFrame(update)
  }
  if (room) {
    window.addEventListener('scroll', preferenceChanged, { passive: true })
    window.addEventListener('resize', preferenceChanged)
  }
  opaque.addEventListener('change', preferenceChanged)
  const appearanceObserver = new MutationObserver(preferenceChanged)
  appearanceObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-material']
  })
  return () => {
    if (room) {
      window.removeEventListener('scroll', preferenceChanged)
      window.removeEventListener('resize', preferenceChanged)
      element.style.removeProperty('--room-left')
      element.style.removeProperty('--room-top')
    }
    observer.disconnect()
    appearanceObserver.disconnect()
    opaque.removeEventListener('change', preferenceChanged)
    element.removeEventListener('glass-deform', deform)
    cancelAnimationFrame(frame)
    svg.remove()
    element.style.removeProperty(property)
    element.removeAttribute('data-glass')
  }
}

type GlassValue = GlassFinish | false | undefined

function setFinish(element: HTMLElement, finish: GlassValue) {
  dispose.get(element)?.()
  if (finish === false) dispose.delete(element)
  else dispose.set(element, opticalLayer(element, finish ?? 'regular'))
}

const glass: ObjectDirective<HTMLElement, GlassValue> = {
  mounted(element, binding) {
    setFinish(element, binding.value)
  },
  updated(element, binding) {
    if (binding.value !== binding.oldValue) setFinish(element, binding.value)
  },
  beforeUnmount(element) {
    setFinish(element, false)
  }
}

export const glassMaterials = {
  install(app: App) {
    app.directive('glass', glass)
    const release = installFeedback()
    const releaseAppearance = installAppearance()
    app.onUnmount(release)
    app.onUnmount(releaseAppearance)
  }
}
