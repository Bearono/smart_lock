import { createRouter, createWebHistory } from 'vue-router'
import { account, ensureAccount, workspacePath } from '../shared/lib/account.ts'

const shell = () => import('./AppLayout.vue')
const profile = () => import('../features/settings/SettingsView.vue')
const entries = () => import('../features/activity/ActivityView.vue')
const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: () => ({ top: 0 }),
  routes: [
    {
      path: '/',
      name: 'UserLogin',
      component: () => import('../features/auth/LoginView.vue'),
      meta: { title: '登录' }
    },
    {
      path: '/guest',
      component: () => import('../features/guests/GuestVerify.vue'),
      meta: { title: '访客通行' }
    },
    {
      path: '/resident',
      component: shell,
      meta: { role: 'user' },
      children: [
        {
          path: '',
          component: () => import('../features/resident/ResidentView.vue'),
          meta: { title: '我的通行' }
        },
        { path: 'records', component: entries, meta: { title: '我的记录' } },
        { path: 'profile', component: profile, meta: { title: '个人资料' } }
      ]
    },
    {
      path: '/admin',
      component: shell,
      meta: { role: 'admin' },
      children: [
        {
          path: '',
          component: () => import('../features/administration/WorkplaceView.vue'),
          meta: { title: '工作台' }
        },
        {
          path: 'residents',
          component: () => import('../features/administration/UsersView.vue'),
          meta: { title: '住户与权限' }
        },
        {
          path: 'devices',
          component: () => import('../features/administration/DevicesView.vue'),
          meta: { title: '设备' }
        },
        { path: 'events', component: entries, meta: { title: '事件记录' } },
        {
          path: 'guests',
          component: () => import('../features/guests/GuestsView.vue'),
          meta: { title: '访客凭证' }
        },
        {
          path: 'demo',
          component: () => import('../features/administration/DemoView.vue'),
          meta: { title: '门口实况' }
        },
        {
          path: 'alerts',
          component: () => import('../features/administration/AlarmsView.vue'),
          meta: { title: '异常提醒' }
        },
        {
          path: 'evidence',
          component: () => import('../features/security/EvidenceView.vue'),
          meta: { title: '安全证据' }
        },
        { path: 'profile', component: profile, meta: { title: '账户设置' } }
      ]
    },
    {
      path: '/dashboard/:old(.*)*',
      meta: { legacy: true },
      component: shell
    },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})
router.beforeEach(async (to, from) => {
  if (to.name === 'UserLogin') {
    if (from.name === 'UserLogin') return
    if (await ensureAccount()) return { path: workspacePath(account.role), replace: true }
    return
  }
  if (!to.meta.role && !to.meta.legacy) return
  if (!(await ensureAccount())) return { name: 'UserLogin' }
  const home = workspacePath(account.role)
  if (to.meta.legacy) {
    const page = to.path.split('/')[2]
    const sections =
      account.role === 'admin'
        ? {
            records: 'events',
            guests: 'guests',
            alarms: 'alerts',
            users: 'residents',
            evidence: 'evidence',
            security: 'profile'
          }
        : { records: 'records', security: 'profile' }
    return { path: sections[page] ? home + '/' + sections[page] : home, replace: true }
  }
  if (to.meta.role !== account.role) return home
})
router.afterEach((to) => {
  document.title = `${to.meta.title || '门禁'} · SmartLock`
})
export default router
