<script setup lang="ts">
import { ref, reactive, watch, onScopeDispose } from 'vue'
import { isAxiosError } from 'axios'
import { useRouter, useRoute } from 'vue-router'
import { auth } from '../../shared/api/index.ts'
import { newPasswordError, setAccount, workspacePath } from '../../shared/lib/account.ts'
import { errorMessage } from '../../shared/lib/presentation.js'
import BrandMark from '../../shared/ui/BrandMark.vue'
import AppearanceToggle from '../../shared/ui/AppearanceToggle.vue'
import AppIcon from '../../shared/ui/AppIcon.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
const router = useRouter()
const route = useRoute()
const mode = ref('login'),
  step = ref(0),
  busy = ref(false),
  error = ref(route.query.step === 'verify' ? '上次身份验证已中断，请重新输入账号密码。' : ''),
  success = ref('')
const preToken = ref(''),
  needsBind = ref(false),
  secret = ref(''),
  qr = ref(''),
  role = ref('user')
const form = reactive({ username: '', password: '', code: '', confirm: '' })
const heading = ref<HTMLHeadingElement | null>(null)
const showPassword = ref(false)
watch([mode, step], () => heading.value?.focus(), { flush: 'post' })
let disposed = false
function clearEnrollment() {
  showPassword.value = false
  preToken.value = ''
  secret.value = ''
  qr.value = ''
  form.code = ''
  form.password = ''
  form.confirm = ''
}
function back() {
  if (busy.value) return
  clearEnrollment()
  step.value = 0
  mode.value = 'login'
  error.value = ''
  if (route.query.step) void router.replace({ name: 'UserLogin' })
}
function registerMode() {
  back()
  mode.value = 'register'
  success.value = ''
}
async function prelogin() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  success.value = ''
  try {
    const response = await auth.prelogin(form.username, form.password)
    if (disposed) return
    if (response.data.authenticated === true && response.data.role === 'user') {
      setAccount(response.data.username, 'user')
      clearEnrollment()
      await router.replace(workspacePath('user'))
      return
    }
    preToken.value = response.data.pre_token
    needsBind.value = !response.data.totp_bound
    secret.value = response.data.secret || ''
    qr.value = response.data.qr_image || ''
    role.value = response.data.role || 'user'
    form.password = ''
    step.value = 1
    await router.replace({ name: 'UserLogin', query: { step: 'verify' } })
  } catch (failure) {
    const response = isAxiosError(failure) ? failure.response : undefined
    if (!disposed)
      error.value =
        response?.data?.status === 'pending'
          ? '账户正在等待管理员审批，请稍后登录。'
          : response?.data?.status === 'rejected'
            ? '账户申请未获批准，请联系管理员。'
            : response?.status === 401
              ? '用户名或密码不正确。请核对项目用户名和密码后重试。'
              : errorMessage(failure, '登录失败，请检查账户与密码')
  } finally {
    if (!disposed) busy.value = false
  }
}
async function verify() {
  if (busy.value || !/^\d{6}$/.test(form.code)) return
  busy.value = true
  error.value = ''
  try {
    const response = needsBind.value
      ? await auth.bindTotpWithPreToken(preToken.value, form.code)
      : await auth.verifyMfa(preToken.value, form.code)
    if (disposed) return
    setAccount(response.data.username || form.username, response.data.role || role.value)
    clearEnrollment()
    await router.replace(workspacePath(response.data.role || role.value))
  } catch (failure) {
    const response = isAxiosError(failure) ? failure.response : undefined
    if (disposed) return
    error.value = errorMessage(failure, '验证码校验失败')
    form.code = ''
    if (response?.data?.restart_login) {
      clearEnrollment()
      step.value = 0
      await router.replace({ name: 'UserLogin' })
    }
  } finally {
    if (!disposed) busy.value = false
  }
}
async function register() {
  if (busy.value) return
  error.value = ''
  success.value = ''
  if (form.password !== form.confirm) {
    error.value = '两次密码不一致'
    return
  }
  error.value = newPasswordError(form.password)
  if (error.value) return
  busy.value = true
  try {
    await auth.register(form.username, form.password)
    if (disposed) return
    clearEnrollment()
    mode.value = 'login'
    success.value = '注册申请已提交。管理员批准后即可登录。'
  } catch (failure) {
    if (!disposed) error.value = errorMessage(failure, '注册失败')
  } finally {
    if (!disposed) busy.value = false
  }
}
onScopeDispose(() => {
  disposed = true
  clearEnrollment()
})
</script>
<template>
  <div class="auth-page">
    <AppearanceToggle v-glass class="auth-appearance" />
    <main v-glass="'sheet'" data-room class="auth-main">
      <div class="auth-card">
        <BrandMark class="auth-identity" />
        <h1 ref="heading" tabindex="-1">
          {{
            mode === 'register'
              ? '创建账户'
              : step === 0
                ? '登录门序'
                : needsBind
                  ? '绑定身份验证器'
                  : '身份验证'
          }}
        </h1>
        <p v-if="mode === 'register'" class="auth-intro subtext">注册后需等待管理员审批。</p>
        <form
          v-if="step === 0"
          class="form-section"
          @submit.prevent="mode === 'register' ? register() : prelogin()"
        >
          <div class="auth-fields">
            <div class="auth-input">
              <AppIcon name="person" />
              <label class="sr-only" for="login-username">用户名</label>
              <input
                id="login-username"
                v-model="form.username"
                autocomplete="username"
                maxlength="160"
                placeholder="用户名"
                required
                :disabled="busy"
              />
            </div>
            <div class="auth-input">
              <AppIcon name="lock" />
              <label class="sr-only" for="login-password">
                {{ mode === 'register' ? '设置密码' : '密码' }}
              </label>
              <div class="auth-password">
                <input
                  id="login-password"
                  v-model="form.password"
                  :type="showPassword ? 'text' : 'password'"
                  :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
                  :minlength="mode === 'register' ? 12 : undefined"
                  :placeholder="mode === 'register' ? '设置密码' : '密码'"
                  required
                  :disabled="busy"
                />
                <button
                  type="button"
                  :disabled="busy"
                  :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                  @click="showPassword = !showPassword"
                >
                  <AppIcon :name="showPassword ? 'eyeOff' : 'eye'" />
                </button>
              </div>
            </div>
            <div v-if="mode === 'register'" class="auth-input">
              <AppIcon name="lock" />
              <label class="sr-only" for="register-confirm">确认密码</label>
              <input
                id="register-confirm"
                placeholder="确认密码"
                v-model="form.confirm"
                type="password"
                autocomplete="new-password"
                required
                :disabled="busy"
              />
            </div>
          </div>
          <p v-if="mode === 'register'" class="subtext">密码至少 12 个字符，最多 72 字节。</p>
          <InlineNotice v-if="error" tone="danger">{{ error }}</InlineNotice>
          <InlineNotice v-if="success" tone="success">{{ success }}</InlineNotice>
          <button v-glass="'clear'" class="button button--primary button--block" :disabled="busy">
            {{ busy ? '正在提交…' : mode === 'register' ? '提交注册申请' : '登录' }}
            <AppIcon name="arrow" :size="17" />
          </button>
        </form>
        <form v-else class="form-section" @submit.prevent="verify">
          <div v-if="needsBind" class="auth-qr">
            <img v-if="qr" :src="qr" alt="使用身份验证器扫描此二维码" width="180" height="180" />
            <p class="subtext">扫描二维码，或手动输入下面的密钥。</p>
            <details style="width: 100%">
              <summary>查看手动登记密钥</summary>
              <p class="mono" style="margin-top: 12px">{{ secret }}</p>
            </details>
          </div>
          <div class="field">
            <label for="login-totp">身份验证器验证码</label>
            <input
              id="login-totp"
              v-model="form.code"
              inputmode="numeric"
              autocomplete="one-time-code"
              maxlength="6"
              pattern="[0-9]{6}"
              placeholder="六位数字验证码"
              required
              :disabled="busy"
            />
          </div>
          <InlineNotice v-if="error" tone="danger">{{ error }}</InlineNotice>
          <button
            v-glass="'clear'"
            class="button button--primary"
            :disabled="busy || !/^\d{6}$/.test(form.code)"
          >
            {{ busy ? '正在验证…' : needsBind ? '完成绑定并登录' : '确认登录' }}
          </button>
        </form>
        <div class="auth-links">
          <button v-if="mode === 'register' || step !== 0" :disabled="busy" @click="back">
            返回登录
          </button>
          <button v-else :disabled="busy" @click="registerMode">创建账户</button>
          <RouterLink v-if="mode === 'login' && step === 0 && !busy" to="/guest">
            使用访客凭证
            <AppIcon name="chevron" :size="16" />
          </RouterLink>
        </div>
      </div>
    </main>
  </div>
</template>
