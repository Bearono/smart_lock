import { reactive } from 'vue'

export const account = reactive({ username: '', role: '', loaded: false })

export function newPasswordError(password: string) {
  if (!password.trim()) return '密码不能全为空白字符'
  if (Array.from(password).length < 12 || new TextEncoder().encode(password).length > 72)
    return '密码至少 12 个字符，最多 72 字节'
  return ''
}

// Retire credentials from older versions; never move them to another JavaScript store.
try {
  for (const key of ['token', 'username', 'role']) localStorage.removeItem(key)
} catch {
  // Storage may be disabled; current sessions do not depend on Web Storage.
}

export function workspacePath(role: string) {
  return role === 'admin' ? '/admin' : '/resident'
}

let pending: Promise<boolean> | undefined

export function setAccount(username: string, role: string) {
  if (typeof username !== 'string' || !username.trim() || !['admin', 'user'].includes(role))
    throw new Error('无效的账户信息')
  pending = undefined
  Object.assign(account, { username, role, loaded: true })
}

export function clearAccount() {
  pending = undefined
  Object.assign(account, { username: '', role: '', loaded: false })
}

async function fetchSession(): Promise<{ data: { username: string; role: string } }> {
  const { auth } = await import('../api/index.ts')
  return auth.session()
}

export async function ensureAccount(loadSession = fetchSession) {
  if (account.loaded) return !!account.username
  if (pending) return pending
  // A login or logout supersedes any outstanding session lookup.
  const lookup: Promise<boolean> = loadSession()
    .then(({ data }) => {
      if (pending === lookup) setAccount(data.username, data.role)
      return account.loaded
    })
    .catch(() => {
      if (pending === lookup) clearAccount()
      return account.loaded
    })
  pending = lookup
  return lookup
}
