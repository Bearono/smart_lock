<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { auth } from '../shared/api/index'
import { account, clearAccount, workspacePath } from '../shared/lib/account'
import { useFloatingSelection } from '../shared/material/selection'
import BrandMark from '../shared/ui/BrandMark.vue'
import AppearanceToggle from '../shared/ui/AppearanceToggle.vue'
import AppIcon from '../shared/ui/AppIcon.vue'
import InlineNotice from '../shared/ui/InlineNotice.vue'

const route = useRoute(),
  router = useRouter()
const activeNav = ref<HTMLElement | null>(null)
useFloatingSelection(activeNav, () => route.path)
const admin = computed(() => account.role === 'admin')
const home = computed(() => workspacePath(account.role))
type NavigationItem = [label: string, compact: string, path: string, icon: string]
const navigation = computed<NavigationItem[]>(() =>
  admin.value
    ? [
        ['工作台', '工作台', '/admin', 'home'],
        ['住户与权限', '住户', '/admin/residents', 'users'],
        ['设备', '设备', '/admin/devices', 'doors'],
        ['事件记录', '事件', '/admin/events', 'records'],
        ['访客凭证', '访客', '/admin/guests', 'guests']
      ]
    : [
        ['我的通行', '我的通行', '/resident', 'doors'],
        ['我的记录', '我的记录', '/resident/records', 'records'],
        ['个人资料', '个人资料', '/resident/profile', 'users']
      ]
)
const utilities: [label: string, path: string, icon: string][] = [
  ['门口实况', '/admin/demo', 'camera'],
  ['异常提醒', '/admin/alerts', 'alarms'],
  ['安全证据', '/admin/evidence', 'shield']
]
const mobile = matchMedia('(max-width: 767px)')
const narrow = ref(mobile.matches)
const scrolled = ref(false)
function layoutChanged() {
  narrow.value = mobile.matches
}
function updateHeader() {
  scrolled.value = window.scrollY > 52
}
onMounted(() => {
  updateHeader()
  mobile.addEventListener('change', layoutChanged)
  window.addEventListener('scroll', updateHeader, { passive: true })
})
onBeforeUnmount(() => {
  mobile.removeEventListener('change', layoutChanged)
  window.removeEventListener('scroll', updateHeader)
})
const signingOut = ref(false),
  error = ref('')
async function logout() {
  if (signingOut.value) return
  signingOut.value = true
  error.value = ''
  try {
    await auth.logout()
    clearAccount()
    await router.replace('/')
  } catch {
    error.value = '退出结果未确认，请检查连接后重试'
  } finally {
    signingOut.value = false
  }
}
</script>
<template>
  <a class="sr-only" href="#main-content">跳到主要内容</a>
  <div
    class="app-layout"
    :data-scrolled="scrolled || undefined"
    :class="admin ? 'admin-layout' : 'resident-layout'"
  >
    <aside v-glass="narrow ? false : 'sidebar'" class="home-sidebar">
      <RouterLink :to="home" class="brand">
        <BrandMark />
        <span>
          <strong class="brand-name">门序</strong>
          <span class="brand-caption">{{ admin ? '管理后台' : '住户服务' }}</span>
        </span>
      </RouterLink>
      <nav
        ref="activeNav"
        v-glass="narrow ? 'regular' : false"
        class="home-navigation"
        aria-label="主要导航"
      >
        <RouterLink
          v-for="[label, compact, path, icon] in navigation"
          :key="path"
          :to="path"
          class="nav-link"
          active-class=""
          exact-active-class="router-link-active"
          :draggable="!narrow"
          :aria-label="label"
          :aria-current="route.path === path ? 'page' : undefined"
        >
          <AppIcon :name="icon" />
          <span class="nav-wide">{{ label }}</span>
          <span class="nav-compact" aria-hidden="true">{{ compact }}</span>
        </RouterLink>
      </nav>
      <nav v-if="admin && !narrow" class="management-navigation" aria-label="安全管理">
        <span class="navigation-label">安全管理</span>
        <RouterLink v-for="[label, path, icon] in utilities" :key="path" :to="path">
          <AppIcon :name="icon" />
          {{ label }}
        </RouterLink>
      </nav>
    </aside>
    <div class="workspace">
      <header v-glass="scrolled ? 'regular' : false" class="home-header">
        <div v-if="scrolled" class="workspace-title">{{ route.meta.title }}</div>
        <RouterLink v-else-if="narrow" :to="home" class="brand">
          <BrandMark />
          <strong>门序</strong>
        </RouterLink>
        <div v-glass="scrolled ? false : 'regular'" class="topbar-actions">
          <AppearanceToggle />
          <RouterLink class="account-link" :to="home + '/profile'" aria-label="账户资料">
            <span class="avatar">{{ account.username.slice(0, 1).toUpperCase() }}</span>
            <span class="account-name">{{ account.username }}</span>
          </RouterLink>
          <button class="icon-button" aria-label="退出登录" :disabled="signingOut" @click="logout">
            <AppIcon name="logout" :size="18" />
          </button>
        </div>
      </header>
      <main id="main-content" class="main-content" tabindex="-1">
        <InlineNotice v-if="error" tone="danger">{{ error }}</InlineNotice>
        <RouterView :key="route.path" />
      </main>
    </div>
  </div>
</template>
