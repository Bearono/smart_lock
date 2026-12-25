<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { auth } from '../shared/api/index'
import { account, clearAccount, workspacePath } from '../shared/lib/account'
import { useFloatingSelection } from '../shared/material/selection'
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
  <div class="app-layout" :class="admin ? 'admin-layout' : 'resident-layout'">
    <aside class="home-sidebar">
      <RouterLink :to="home" class="brand">
        <span class="brand-symbol"><AppIcon name="home" :size="24" /></span>
        <span>
          <strong class="brand-name">安居</strong>
          <span class="brand-caption">{{ admin ? '管理后台' : '住户服务' }}</span>
        </span>
      </RouterLink>
      <nav ref="activeNav" v-glass class="home-navigation" aria-label="主要导航">
        <RouterLink
          v-for="[label, compact, path, icon] in navigation"
          :key="path"
          :to="path"
          class="nav-link"
          active-class=""
          exact-active-class="router-link-active"
          :aria-label="label"
          :aria-current="route.path === path ? 'page' : undefined"
        >
          <AppIcon :name="icon" />
          <span class="nav-wide">{{ label }}</span>
          <span class="nav-compact" aria-hidden="true">{{ compact }}</span>
          <span class="nav-indicator" />
        </RouterLink>
      </nav>
    </aside>
    <div class="workspace">
      <header class="home-header">
        <div class="workspace-heading">
          <AppIcon :name="admin ? 'shield' : 'home'" :size="17" />
          <strong>{{ admin ? '管理后台' : '住户服务' }}</strong>
        </div>
        <div v-glass class="topbar-actions">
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
