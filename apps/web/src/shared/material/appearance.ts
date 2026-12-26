import { ref, watch } from 'vue'

type Appearance = 'system' | 'light' | 'dark'
const schemeKey = 'smartlock.color-scheme'
const defaultTint = 25
const tintKey = 'smartlock.material-tint'

function read(key: string) {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function readScheme(): Appearance {
  const value = read(schemeKey)
  return value === 'dark' || value === 'light' ? value : 'system'
}

function readTint() {
  const value = Number(read(tintKey) ?? defaultTint)
  return Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : defaultTint
}

export const materialTint = ref(readTint())
export const appearance = ref<Appearance>(readScheme())
export const darkMode = ref(false)
export function toggleScheme() {
  appearance.value = darkMode.value ? 'light' : 'dark'
}

export function installAppearance() {
  const system = matchMedia('(prefers-color-scheme: dark)')
  const root = document.documentElement
  const sync = () => {
    darkMode.value = appearance.value === 'system' ? system.matches : appearance.value === 'dark'
    const scheme = darkMode.value ? 'dark' : 'light'
    if (root.dataset.scheme !== scheme) root.dataset.scheme = scheme
    const minimum =
      parseFloat(getComputedStyle(root).getPropertyValue('--material-min-opacity')) || 0.6
    const tint = Number.isFinite(materialTint.value)
      ? Math.min(100, Math.max(0, materialTint.value))
      : defaultTint
    root.style.setProperty('--material-opacity', String(minimum + (tint * (1 - minimum)) / 100))
    const material = tint === 100 ? 'opaque' : 'glass'
    if (root.dataset.material !== material) root.dataset.material = material
  }
  const stop = watch([appearance, materialTint], () => {
    sync()
    try {
      localStorage.setItem(schemeKey, appearance.value)
      localStorage.setItem(tintKey, String(materialTint.value))
    } catch {
      // Private browsing must not block a local change.
    }
  })
  const storageChanged = (event: StorageEvent) => {
    if (!event.key || event.key === tintKey) materialTint.value = readTint()
    if (!event.key || event.key === schemeKey) appearance.value = readScheme()
  }
  sync()
  system.addEventListener('change', sync)
  window.addEventListener('storage', storageChanged)
  return () => {
    stop()
    system.removeEventListener('change', sync)
    window.removeEventListener('storage', storageChanged)
  }
}
