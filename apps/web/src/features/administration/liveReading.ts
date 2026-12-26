// A response can arrive late, or the device can repeat its last sample.
// A repeated sample must never extend its previous deadline.
const maxSilenceMs = 3000

export function readingLifetime(ttl: unknown, elapsed: number) {
  const budget = ttl == null ? maxSilenceMs : Number(ttl)
  if (!Number.isFinite(budget) || !Number.isFinite(elapsed) || elapsed < 0) return 0
  return Math.max(0, Math.min(maxSilenceMs, budget) - elapsed)
}

export function liveReading(signal: AbortSignal, onExpire: () => void) {
  let last = ''
  let timer: ReturnType<typeof setTimeout> | undefined
  function cancel() {
    clearTimeout(timer)
    timer = undefined
  }
  signal.addEventListener('abort', cancel, { once: true })
  function expire() {
    cancel()
    if (!signal.aborted) onExpire()
  }
  function accept(id: string, ttl: unknown, started: number) {
    if (signal.aborted) return false
    const remaining = readingLifetime(ttl, performance.now() - started)
    if (!remaining || !id) {
      expire()
      return false
    }
    if (last === id) return timer !== undefined
    last = id
    cancel()
    timer = setTimeout(expire, remaining)
    return true
  }
  return { accept, expire }
}
