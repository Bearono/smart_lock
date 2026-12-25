<script setup lang="ts">
import type { Member } from '../../shared/api/records'
import { ref, computed, watch } from 'vue'
import { admin, mfa } from '../../shared/api/index.ts'
import { useResource } from '../../shared/lib/useResource.ts'
import { device } from '../../shared/api'
import { portal, type Enrollment } from '../../shared/api/portal'
import { enrollmentLabel } from '../../shared/lib/passage'
import { useRoute } from 'vue-router'
import { errorMessage, serverTime } from '../../shared/lib/presentation.js'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'
import StatusBadge from '../../shared/ui/StatusBadge.vue'
import AppDialog from '../../shared/ui/AppDialog.vue'
const route = useRoute()
const deviceList = useResource(device.getStatus, [])
const devices = computed(() => deviceList.data.value.filter((door) => door.enabled))
const disabledIds = computed(
  () => new Set(deviceList.data.value.filter((door) => !door.enabled).map((door) => door.device_id))
)
const enrollments = useResource<Enrollment[], [number]>(
  async (id) => ({ data: (await portal.enrollments(id)).data.items }),
  []
)
const enrollmentBusy = ref(false),
  enrollmentError = ref(''),
  enrollmentDevice = ref(''),
  templateName = ref(''),
  ownerConfirmed = ref(false),
  importOpen = ref(false)
const filter = ref(''),
  search = ref(''),
  selected = ref<Member | null>(null),
  pendingAction = ref<{ type: string; user: Member } | null>(null)
const actionBusy = ref(false),
  actionError = ref(''),
  success = ref(''),
  rowBusy = ref<Record<string, boolean>>({}),
  grantErrors = ref<Record<string, string>>({})
const users = useResource<Member[]>(() => admin.listUsers(filter.value || undefined), [])
const { data, error, loading } = users
const resumeAttempt = computed(
  () =>
    enrollments.data.value.find(
      (item) => item.device_id === enrollmentDevice.value && item.status === 'activating'
    )?.resume_attempt || undefined
)
const grants = useResource<
  { ownerId: number; device_ids: string[]; has_locked_binding: boolean } | null,
  [number]
>(async (id: number) => {
  const response = await admin.userDevices(id)
  return { data: { ...response.data, ownerId: id } }
}, null)
const grantIds = computed(() =>
  grants.data.value?.ownerId === selected.value?.id ? grants.data.value?.device_ids || [] : []
)
const grantDevices = computed(() =>
  [...new Set([...devices.value.map((item) => item.device_id), ...grantIds.value])].sort()
)
const visibleUsers = computed(() =>
  data.value.filter((user: Member) =>
    user.username.toLowerCase().includes(search.value.toLowerCase())
  )
)
const labels: Record<string, string> = { pending: '待审批', approved: '已批准', rejected: '已拒绝' }
async function select(user: Member) {
  selected.value = user
  templateName.value = user.username
  ownerConfirmed.value = false
  success.value = ''
  grantErrors.value = {}
  const requested = user.id === Number(route.query.user_id) && route.query.device_id
  enrollmentDevice.value = requested
    ? devices.value.find((d) => d.device_id === requested)?.device_id || ''
    : devices.value.length === 1
      ? (devices.value[0]?.device_id ?? '')
      : ''
  enrollmentError.value = ''
  enrollments.reset()
  grants.reset()
  await Promise.all([grants.load(user.id), enrollments.load(user.id)])
}
function openImport(user: Member) {
  importOpen.value = true
  enrollmentError.value = ''
  ownerConfirmed.value = false
  templateName.value = user.username
}
async function decline(item: Enrollment) {
  if (enrollmentBusy.value || selected.value?.id !== item.user_id) return
  enrollmentBusy.value = true
  enrollmentError.value = ''
  success.value = ''
  try {
    await portal.declineEnrollment(item)
    if (selected.value?.id === item.user_id) success.value = '已退回登记申请'
  } catch (failure) {
    if (selected.value?.id === item.user_id)
      enrollmentError.value = errorMessage(failure, '请重新核对登记申请')
  } finally {
    if (selected.value?.id === item.user_id) await enrollments.load(item.user_id)
    enrollmentBusy.value = false
  }
}
async function startEnrollment(importExisting = false) {
  const user = selected.value
  if (!user || !enrollmentDevice.value || enrollmentBusy.value) return
  enrollmentBusy.value = true
  enrollmentError.value = ''
  success.value = ''
  try {
    if (importExisting) {
      if (!ownerConfirmed.value || !templateName.value.trim()) return
      await portal.importEnrollment(user.id, enrollmentDevice.value, templateName.value.trim())
    } else await portal.enroll(user.id, enrollmentDevice.value, resumeAttempt.value)
    if (selected.value?.id === user.id) {
      success.value = importExisting ? '已关联现有人脸模板' : '人脸登记已完成'
      ownerConfirmed.value = false
      importOpen.value = false
    }
  } catch (failure) {
    if (selected.value?.id === user.id)
      enrollmentError.value = errorMessage(failure, '采集结果未确认，请刷新登记状态')
  } finally {
    if (selected.value?.id === user.id) await enrollments.load(user.id)
    enrollmentBusy.value = false
  }
}
async function setGrant(id: string, granted: boolean) {
  const userId = selected.value?.id
  if (!userId || rowBusy.value[id]) return
  rowBusy.value = { ...rowBusy.value, [id]: true }
  grantErrors.value = { ...grantErrors.value, [id]: '' }
  try {
    await admin.setDeviceGrant(userId, id, granted)
    if (selected.value?.id === userId) await grants.load(userId)
  } catch (failure) {
    if (selected.value?.id === userId) {
      grantErrors.value = {
        ...grantErrors.value,
        [id]: errorMessage(failure, '授权结果未确认，请重新查询')
      }
      await grants.load(userId)
    }
  } finally {
    rowBusy.value = { ...rowBusy.value, [id]: false }
  }
}
function ask(type: string, user: Member) {
  pendingAction.value = { type, user }
  actionError.value = ''
}
async function perform() {
  if (actionBusy.value || !pendingAction.value) return
  actionBusy.value = true
  actionError.value = ''
  success.value = ''
  const { type, user } = pendingAction.value
  try {
    if (type === 'approve') await admin.approve(user.id, user.status)
    else if (type === 'reject') await admin.reject(user.id, user.status)
    else await mfa.adminUnlock(user.username)
    pendingAction.value = null
    success.value = '操作已完成'
    if (selected.value?.id === user.id) clearSelection()
    await users.load()
  } catch (failure) {
    if ((failure as { response?: { status?: number } })?.response?.status === 409) {
      pendingAction.value = null
      await refreshUsers()
    }
    actionError.value = errorMessage(failure, '操作结果未确认，请刷新用户信息核查')
  } finally {
    actionBusy.value = false
  }
}
function clearSelection() {
  selected.value = null
  importOpen.value = false
  grants.reset()
  enrollments.reset()
}
async function refreshUsers() {
  const targetId = selected.value?.id ?? Number(route.query.user_id)
  clearSelection()
  const [members] = await Promise.all([users.load(), deviceList.load()])
  if (!members || selected.value || members !== data.value) return
  const target = members.find((member) => member.id === targetId)
  if (target) await select(target)
}
watch(
  () => [route.query.status, route.query.user_id, route.query.device_id],
  () => {
    filter.value = route.query.status === 'pending' ? 'pending' : ''
    selected.value = null
    users.reset()
    void refreshUsers()
  },
  { immediate: true }
)
function changeFilter() {
  clearSelection()
  users.reset()
  void users.load()
}
</script>
<template>
  <PageHeading title="住户与权限">
    <button class="button" :disabled="loading || enrollmentBusy" @click="refreshUsers">
      刷新用户
    </button>
  </PageHeading>
  <div class="stack">
    <InlineNotice v-if="error" tone="danger">{{ error }}</InlineNotice>
    <InlineNotice v-if="!pendingAction && actionError" tone="warning">
      {{ actionError }}
    </InlineNotice>
    <InlineNotice v-if="success" tone="success">{{ success }}</InlineNotice>
    <div class="split-page">
      <section class="panel">
        <div class="filters">
          <div class="field">
            <label for="user-status">账户状态</label>
            <select id="user-status" v-model="filter" @change="changeFilter">
              <option value="">全部状态</option>
              <option value="pending">待审批</option>
              <option value="approved">已批准</option>
              <option value="rejected">已拒绝</option>
            </select>
          </div>
          <div class="field field--search">
            <label for="user-search">搜索当前列表</label>
            <input id="user-search" v-model="search" placeholder="输入用户名" />
          </div>
        </div>
        <div v-if="loading" class="loading-line" />
        <div class="table-scroll">
          <table v-if="visibleUsers.length" class="responsive-table">
            <thead>
              <tr>
                <th>用户</th>
                <th>角色</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="user in visibleUsers" :key="user.id">
                <td data-label="用户">
                  <div>
                    <strong>{{ user.username }}</strong>
                    <p class="subtext">{{ serverTime(user.created_at) }}</p>
                  </div>
                </td>
                <td data-label="角色">{{ user.role === 'admin' ? '管理员' : '用户' }}</td>
                <td data-label="状态">
                  <StatusBadge
                    :tone="
                      user.status === 'approved'
                        ? 'success'
                        : user.status === 'pending'
                          ? 'warning'
                          : 'neutral'
                    "
                  >
                    {{ labels[user.status] || user.status }}
                  </StatusBadge>
                </td>
                <td data-label="操作">
                  <div class="button-group">
                    <button class="table-action" @click="select(user)">管理权限</button>
                    <button
                      v-if="user.role !== 'admin' && user.status !== 'approved'"
                      class="table-action"
                      @click="ask('approve', user)"
                    >
                      批准
                    </button>
                    <button
                      v-if="user.role !== 'admin' && user.status !== 'rejected'"
                      class="table-action"
                      @click="ask('reject', user)"
                    >
                      拒绝
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
          <EmptyState
            v-else
            :title="loading ? '正在加载用户' : error ? '用户加载失败' : '暂无匹配用户'"
            icon="users"
          />
        </div>
      </section>
      <section class="panel">
        <template v-if="selected">
          <div class="panel-head">
            <div>
              <h3>{{ selected.username }}</h3>
            </div>
            <StatusBadge :tone="selected.status === 'approved' ? 'success' : 'neutral'">
              {{ labels[selected.status] }}
            </StatusBadge>
          </div>
          <div class="panel-body stack">
            <InlineNotice v-if="deviceList.error.value" tone="danger">
              {{ deviceList.error.value }}
            </InlineNotice>
            <section v-if="selected.status === 'approved'" class="stack stack--small">
              <h3>现场人脸登记</h3>
              <InlineNotice v-if="enrollmentError || enrollments.error.value" tone="danger">
                {{ enrollmentError || enrollments.error.value }}
              </InlineNotice>
              <p v-for="item in enrollments.data.value" :key="item.device_id ?? ''" class="subtext">
                {{ item.display_name || item.device_id || '待分配门' }} ·
                {{ enrollmentLabel(item.status) }}
                <template v-if="item.enrolled">· 已有人脸模板</template>
                <button
                  v-if="item.request_ref"
                  class="table-action"
                  :disabled="enrollmentBusy"
                  @click="decline(item)"
                >
                  退回申请
                </button>
              </p>
              <form class="form-section" @submit.prevent="startEnrollment()">
                <div class="field">
                  <label for="enroll-device">采集设备</label>
                  <select
                    id="enroll-device"
                    v-model="enrollmentDevice"
                    required
                    :disabled="enrollmentBusy"
                  >
                    <option disabled value="">选择设备</option>
                    <option v-for="door in devices" :key="door.device_id" :value="door.device_id">
                      {{ door.display_name || door.device_id }}
                    </option>
                  </select>
                </div>
                <p v-if="resumeAttempt" class="subtext">已取得采集样本，请核对设备上的激活结果。</p>
                <p v-else class="subtext">请核对本人身份，并让该住户正对所选设备。</p>
                <button
                  class="button button--primary"
                  :disabled="
                    !enrollmentDevice ||
                    enrollmentBusy ||
                    enrollments.loading.value ||
                    !!enrollments.error.value
                  "
                >
                  {{
                    resumeAttempt
                      ? enrollmentBusy
                        ? '正在确认…'
                        : '重新确认激活'
                      : enrollmentBusy
                        ? '正在采集…'
                        : '确认身份并开始采集'
                  }}
                </button>
              </form>
              <button
                class="table-action"
                :disabled="
                  !enrollmentDevice ||
                  enrollmentBusy ||
                  !!resumeAttempt ||
                  enrollments.loading.value ||
                  !!enrollments.error.value
                "
                @click="openImport(selected)"
              >
                关联设备已有模板
              </button>
            </section>
            <h3>通行授权</h3>
            <InlineNotice v-if="grants.error.value" tone="danger">
              {{ grants.error.value }}
              <button class="table-action" @click="grants.load(selected.id)">重试</button>
            </InlineNotice>
            <div v-if="grants.loading.value" class="loading-line" />
            <template v-if="!grants.loading.value && !grants.error.value">
              <EmptyState v-if="!grantDevices.length" title="暂无已上报或已授权设备" icon="doors" />
              <div
                v-for="id in grantDevices"
                :key="`${selected.id}-${id}`"
                class="stack stack--small"
              >
                <div class="device-grant-row">
                  <div>
                    <p class="mono">{{ id }}</p>
                    <p class="subtext">
                      {{
                        disabledIds.has(id)
                          ? '设备未启用 · 保留授权'
                          : grantIds.includes(id)
                            ? '已授权'
                            : '未授权'
                      }}
                    </p>
                  </div>
                  <button
                    class="button button--small"
                    :disabled="
                      rowBusy[id] || (selected.status !== 'approved' && !grantIds.includes(id))
                    "
                    @click="setGrant(id, !grantIds.includes(id))"
                  >
                    {{ rowBusy[id] ? '提交中…' : grantIds.includes(id) ? '撤销权限' : '授予权限' }}
                  </button>
                </div>
                <InlineNotice v-if="grantErrors[id]" tone="danger">
                  {{ grantErrors[id] }}
                </InlineNotice>
              </div>
            </template>
            <button
              v-if="
                selected.status === 'approved' &&
                grants.data.value?.ownerId === selected.id &&
                grants.data.value.has_locked_binding
              "
              class="button"
              @click="ask('unlock', selected)"
            >
              解除该用户的设备认证锁定
            </button>
          </div>
        </template>
        <EmptyState
          v-else
          title="选择一个用户"
          description="查看设备权限并处理认证限制。"
          icon="users"
        />
      </section>
    </div>
  </div>
  <AppDialog
    v-if="importOpen && selected"
    title="关联现有人脸模板"
    @close="!enrollmentBusy && (importOpen = false)"
  >
    <form class="form-section" @submit.prevent="startEnrollment(true)">
      <p>
        住户「{{ selected.username }}」 ·
        {{
          devices.find((d) => d.device_id === enrollmentDevice)?.display_name || enrollmentDevice
        }}
      </p>
      <div class="field">
        <label for="template-name">设备上的原模板名称</label>
        <input
          id="template-name"
          v-model="templateName"
          maxlength="160"
          required
          @input="ownerConfirmed = false"
        />
      </div>
      <label class="ownership-check">
        <input v-model="ownerConfirmed" type="checkbox" required />
        <span>已核实此模板属于该住户本人</span>
      </label>
      <InlineNotice v-if="enrollmentError" tone="danger">{{ enrollmentError }}</InlineNotice>
      <button
        class="button button--primary"
        :disabled="enrollmentBusy || !ownerConfirmed || !templateName.trim()"
      >
        确认关联
      </button>
    </form>
  </AppDialog>
  <AppDialog
    v-if="pendingAction"
    :title="
      pendingAction.type === 'approve'
        ? '批准账户'
        : pendingAction.type === 'reject'
          ? '拒绝账户'
          : '解除认证锁定'
    "
    @close="!actionBusy && (pendingAction = null)"
  >
    <div class="stack">
      <p v-if="pendingAction.type === 'approve'">
        批准「{{ pendingAction.user.username }}」的账户？设备访问权限需要另行分配。
      </p>
      <p v-else-if="pendingAction.type === 'reject'">
        拒绝「{{ pendingAction.user.username }}」的账户，将撤销相关访问能力。
      </p>
      <p v-else>
        解除「{{
          pendingAction.user.username
        }}」的设备认证锁定并重置相关失败计数。此操作可能影响该用户的多个设备绑定。
      </p>
      <InlineNotice v-if="actionError" tone="danger">{{ actionError }}</InlineNotice>
      <div class="button-group">
        <button
          class="button"
          :class="pendingAction.type === 'reject' ? 'button--danger' : 'button--primary'"
          :disabled="actionBusy"
          @click="perform"
        >
          {{ actionBusy ? '处理中…' : '确认操作' }}
        </button>
        <button class="button" :disabled="actionBusy" @click="pendingAction = null">返回</button>
      </div>
    </div>
  </AppDialog>
</template>
