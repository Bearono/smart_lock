import { nextTick, onMounted, onBeforeUnmount, watch, type Ref } from 'vue'
import { advanceSpring, springSettled } from './spring.js'

// A single selection lens travels between destinations. Link geometry and hit
// targets stay unchanged; only the decorative layer moves.
export function useFloatingSelection(element: Ref<HTMLElement | null>, route: () => string) {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const current = (['x', 'y', 'w', 'h'] as const).map((key) => ({
    key,
    position: 0,
    velocity: 0,
    target: 0
  }))
  let frame = 0,
    previous = 0,
    initialized = false
  let observer: ResizeObserver | null = null
  // Dragging moves only the capsule. The underlying links keep their
  // native click, keyboard, and screen-reader navigation.
  const events = new AbortController()
  let drag: { pointer: number; start: number; moving: boolean } | null = null
  function start(event: PointerEvent) {
    const nav = element.value
    if (
      !nav ||
      !event.isPrimary ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.altKey ||
      event.shiftKey ||
      !nav.hasAttribute('data-glass') ||
      !(event.target instanceof Element && event.target.closest('a'))
    )
      return
    drag = { pointer: event.pointerId, start: event.clientX, moving: false }
  }
  function move(event: PointerEvent) {
    const nav = element.value
    if (!nav || drag?.pointer !== event.pointerId) return
    if (!drag.moving) {
      if (Math.abs(event.clientX - drag.start) < 8) return
      nav.setPointerCapture(event.pointerId)
      drag.moving = true
      nav.dataset.dragging = ''
    }
    const hit = document.elementFromPoint(event.clientX, event.clientY)?.closest('a')
    if (!hit || !nav.contains(hit)) return
    const x = event.clientX - nav.getBoundingClientRect().left - nav.clientLeft
    const pull = reduced.matches ? 0 : (x - hit.offsetLeft - hit.offsetWidth / 2) * 0.65
    measure(hit, pull)
  }
  function stop(event?: PointerEvent) {
    if (!drag || (event && event.pointerId !== drag.pointer)) return
    const moving = drag.moving
    drag = null
    const nav = element.value
    if (!moving || !nav) return
    delete nav.dataset.dragging
    if (event?.type === 'pointerup') {
      const hit = document.elementFromPoint(event.clientX, event.clientY)?.closest('a')
      if (hit && nav.contains(hit)) hit.click()
    }
    measure()
  }
  function paint() {
    const nav = element.value
    if (!nav) return
    for (const { key, position } of current) {
      nav.style.setProperty(`--selection-${key}`, `${position}px`)
    }
  }
  function finish() {
    cancelAnimationFrame(frame)
    frame = 0
    previous = 0
    current.forEach((state) => {
      state.position = state.target
      state.velocity = 0
    })
    paint()
  }
  function tick(now: number) {
    const elapsed = previous ? (now - previous) / 1000 : 1 / 60
    previous = now
    current.forEach((state) => Object.assign(state, advanceSpring(state, state.target, elapsed)))
    paint()
    if (current.every((state) => springSettled(state, state.target))) finish()
    else frame = requestAnimationFrame(tick)
  }
  function measure(preview?: HTMLElement, pull = 0) {
    const nav = element.value
    const active = preview ?? nav?.querySelector<HTMLElement>('a[aria-current="page"]')
    if (!nav) return
    nav.dataset.selection = ''
    nav.style.setProperty('--selection-opacity', active ? '1' : '0')
    if (!active) {
      finish()
      initialized = false
      return
    }
    const bounds = {
      x: active.offsetLeft + pull,
      y: active.offsetTop,
      w: active.offsetWidth,
      h: active.offsetHeight
    }
    for (const state of current) state.target = bounds[state.key]
    if (!initialized || reduced.matches || document.hidden) {
      finish()
      initialized = true
    } else if (!frame) frame = requestAnimationFrame(tick)
  }
  function layoutChanged() {
    stop()
    initialized = false
    measure()
  }
  watch(route, () => nextTick(measure), { flush: 'post' })
  onMounted(() => {
    measure()
    observer = new ResizeObserver(layoutChanged)
    const nav = element.value
    if (nav) {
      observer.observe(nav)
      const options = { signal: events.signal, passive: true }
      nav.addEventListener('pointerdown', start, options)
      nav.addEventListener('pointermove', move, options)
      window.addEventListener('pointerup', stop, options)
      window.addEventListener('pointercancel', stop, options)
      window.addEventListener('blur', layoutChanged, options)
      reduced.addEventListener('change', layoutChanged, options)
    }
  })
  onBeforeUnmount(() => {
    observer?.disconnect()
    events.abort()
    cancelAnimationFrame(frame)
  })
}
