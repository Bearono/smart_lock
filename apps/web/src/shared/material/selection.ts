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
  function measure() {
    const nav = element.value
    const active = nav?.querySelector<HTMLElement>('a[aria-current="page"]')
    if (!nav) return
    nav.dataset.selection = ''
    nav.style.setProperty('--selection-opacity', active ? '1' : '0')
    if (!active) {
      finish()
      initialized = false
      return
    }
    const bounds = {
      x: active.offsetLeft,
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
  watch(route, () => nextTick(measure), { flush: 'post' })
  onMounted(() => {
    measure()
    observer = new ResizeObserver(measure)
    if (element.value) observer.observe(element.value)
    reduced.addEventListener('change', measure)
  })
  onBeforeUnmount(() => {
    observer?.disconnect()
    reduced.removeEventListener('change', measure)
    cancelAnimationFrame(frame)
  })
}
