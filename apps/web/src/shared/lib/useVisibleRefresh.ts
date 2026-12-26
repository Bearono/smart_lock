import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'

/** Suppress cached live values across tab suspension until the first fresh response. */
export function useVisibleRefresh(
  resource: { load: () => Promise<unknown>; loading: Ref<boolean> },
  interval: number,
  shouldPoll: () => boolean = () => true
) {
  const stale = ref(true)
  let timer: number
  let generation = 0

  async function refresh() {
    if (document.hidden) return
    const current = ++generation
    const result = await resource.load()
    if (current === generation) stale.value = result === undefined
  }
  function visibilityChanged() {
    generation++
    stale.value = true
    if (!document.hidden) void refresh()
  }
  onMounted(() => {
    void refresh()
    timer = window.setInterval(() => {
      if (!resource.loading.value && shouldPoll()) void refresh()
    }, interval)
    document.addEventListener('visibilitychange', visibilityChanged)
  })
  onBeforeUnmount(() => {
    generation++
    clearInterval(timer)
    document.removeEventListener('visibilitychange', visibilityChanged)
  })
  return { stale, refresh }
}
