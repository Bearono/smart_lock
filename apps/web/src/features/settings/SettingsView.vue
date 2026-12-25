<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { auth } from '../../shared/api'
import { portal, type Overview } from '../../shared/api/portal'
import { account, clearAccount, newPasswordError } from '../../shared/lib/account'
import { useResource } from '../../shared/lib/useResource'
import { enrollmentSummary } from '../../shared/lib/passage'
import { errorMessage } from '../../shared/lib/presentation'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import AppearanceSettings from './AppearanceSettings.vue'
const router = useRouter()
const isAdmin = computed(() => account.role === 'admin')
const overview = useResource<Overview>(portal.overview, { doors: [], pending_request: false })
const currentPassword = ref(''),
  password = ref(''),
  confirm = ref(''),
  code = ref(''),
  busy = ref(false),
  passwordError = ref('')
const registering = ref(false),
  enrollError = ref(''),
  feedback = ref('')
async function updateEnrollment(deviceId?: string, requestRef?: string | null) {
  if (registering.value) return
  registering.value = true
  enrollError.value = ''
  feedback.value = ''
  try {
    if (requestRef) await portal.cancelEnrollment(requestRef, deviceId)
    else await portal.requestEnrollment(deviceId)
    feedback.value = requestRef ? '已撤回登记申请' : '已提交登记申请'
  } catch (failure) {
    enrollError.value = errorMessage(failure, '申请未确认，请刷新后查看')
  } finally {
    await overview.load()
    registering.value = false
  }
}
async function changePassword() {
  if (busy.value) return
  passwordError.value = ''
  if (password.value !== confirm.value) {
    passwordError.value = '两次新密码不一致'
    return
  }
  passwordError.value = newPasswordError(password.value)
  if (passwordError.value) return
  busy.value = true
  try {
    await auth.changePassword(
      currentPassword.value,
      password.value,
      isAdmin.value ? code.value : undefined
    )
    clearAccount()
    await router.replace('/')
  } catch (failure) {
    passwordError.value = errorMessage(failure, '修改失败')
  } finally {
    busy.value = false
    currentPassword.value = ''
    password.value = ''
    confirm.value = ''
    code.value = ''
  }
}
onMounted(() => {
  if (!isAdmin.value) overview.load()
})
</script>
<template>
  <PageHeading :title="isAdmin ? '账户设置' : '个人资料'" />
  <div class="stack">
    <section v-if="!isAdmin" class="panel">
      <div class="panel-head">
        <h2>人脸登记</h2>
        <button class="table-action" @click="overview.load()">刷新</button>
      </div>
      <div class="panel-body stack">
        <InlineNotice v-if="overview.error.value || enrollError" tone="danger">
          {{ overview.error.value || enrollError }}
        </InlineNotice>
        <InlineNotice v-if="feedback" tone="success">{{ feedback }}</InlineNotice>
        <div
          v-for="door in overview.data.value.doors"
          :key="door.device_id"
          class="device-grant-row"
        >
          <div>
            <h3>{{ door.display_name || door.device_id }}</h3>
            <p class="subtext">{{ enrollmentSummary(door) }}</p>
            <p v-if="door.locked" class="subtext">设备认证已锁定，请联系管理员解除。</p>
          </div>
          <button
            v-if="door.request_ref"
            class="button button--small"
            :disabled="registering"
            @click="updateEnrollment(door.device_id, door.request_ref)"
          >
            撤回申请
          </button>
          <button
            v-else
            class="button button--small"
            :disabled="
              door.enabled === false ||
              registering ||
              ['requested', 'capturing', 'activating'].includes(door.enrollment_status)
            "
            @click="updateEnrollment(door.device_id)"
          >
            {{ door.enabled === false ? '设备未启用' : door.enrolled ? '申请更新' : '申请登记' }}
          </button>
        </div>
        <div
          v-if="
            !overview.loading.value &&
            !overview.error.value &&
            (!overview.data.value.doors.length || overview.data.value.pending_request)
          "
          class="device-grant-row"
        >
          <span>{{ overview.data.value.pending_request ? '登记申请待处理' : '尚未登记人脸' }}</span>
          <button
            class="button"
            :disabled="
              registering ||
              (overview.data.value.pending_request && !overview.data.value.request_ref)
            "
            @click="updateEnrollment(undefined, overview.data.value.request_ref)"
          >
            {{ overview.data.value.pending_request ? '撤回申请' : '申请登记' }}
          </button>
        </div>
      </div>
    </section>
    <section class="panel">
      <div class="panel-head">
        <h2>账户密码</h2>
        <span class="subtext">{{ account.username }}</span>
      </div>
      <form class="panel-body form-section" @submit.prevent="changePassword">
        <div class="field">
          <label for="old-password">当前密码</label>
          <input
            id="old-password"
            v-model="currentPassword"
            type="password"
            autocomplete="current-password"
            required
          />
        </div>
        <div class="field">
          <label for="new-password">新密码</label>
          <input
            id="new-password"
            v-model="password"
            type="password"
            autocomplete="new-password"
            minlength="12"
            required
          />
        </div>
        <div class="field">
          <label for="confirm-password">确认新密码</label>
          <input
            id="confirm-password"
            v-model="confirm"
            type="password"
            autocomplete="new-password"
            minlength="12"
            required
          />
        </div>
        <div v-if="isAdmin" class="field">
          <label for="password-code">身份验证器验证码</label>
          <input
            id="password-code"
            v-model="code"
            inputmode="numeric"
            autocomplete="one-time-code"
            pattern="[0-9]{6}"
            maxlength="6"
            required
          />
        </div>
        <InlineNotice v-if="passwordError" tone="danger">{{ passwordError }}</InlineNotice>
        <div><button class="button" :disabled="busy">修改密码并重新登录</button></div>
      </form>
    </section>
    <AppearanceSettings />
  </div>
</template>
