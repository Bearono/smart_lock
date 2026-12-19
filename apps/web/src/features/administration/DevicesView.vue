<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { device, admin } from '../../shared/api'
import type { Device } from '../../shared/api/contracts'
import { portal, type Entry } from '../../shared/api/portal'
import { entryLabel, entryReason } from '../../shared/lib/passage'
import { useResource } from '../../shared/lib/useResource'
import { cameraState, lockState, serverTime, errorMessage } from '../../shared/lib/presentation'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import StatusBadge from '../../shared/ui/StatusBadge.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'
import AppDialog from '../../shared/ui/AppDialog.vue'
const connected = ref(false)
const devices = useResource<Device[]>(async () => {
  try {
    const result = await device.getStatus()
    connected.value = true
    return { data: result.data as Device[] }
  } catch (failure) {
    connected.value = false
    throw failure
  }
}, [])
const { data, loading, error } = devices
const reviewing = ref<Device | null>(null)
const history = useResource<Entry[], [string]>(
  async (id) => ({ data: (await portal.entries(true, 1, 5, id)).data.items }),
  []
)
function review(door: Device) {
  reviewing.value = door
  void history.load(door.device_id)
}
const actuatorLabels: Record<Device['actuator_status'], string> = {
  AVAILABLE: '可用',
  UNAVAILABLE: '不可用',
  ERROR: '异常',
  UNKNOWN: '未知'
}
const editing = ref<Device | null>(null),
  name = ref(''),
  busy = ref(false),
  saveError = ref('')
function edit(door: Device) {
  editing.value = door
  name.value = door.display_name || ''
  saveError.value = ''
}
async function save() {
  if (!editing.value || busy.value || !name.value.trim()) return
  busy.value = true
  saveError.value = ''
  try {
    await admin.renameDevice(editing.value.device_id, name.value.trim())
    editing.value = null
    await devices.load()
  } catch (e) {
    saveError.value = errorMessage(e, '未能保存设备名称')
  } finally {
    busy.value = false
  }
}
let poll: number
function refreshVisible() {
  if (!document.hidden && !loading.value) void devices.load()
}
onMounted(() => {
  refreshVisible()
  poll = window.setInterval(refreshVisible, 5000)
  document.addEventListener('visibilitychange', refreshVisible)
})
onBeforeUnmount(() => {
  clearInterval(poll)
  document.removeEventListener('visibilitychange', refreshVisible)
})
function online(door: Device) {
  return door.enabled && door.is_online && connected.value
}
</script>
<template>
  <PageHeading title="设备">
    <button class="button" :disabled="loading" @click="devices.load()">刷新</button>
  </PageHeading>
  <InlineNotice v-if="error" tone="danger">{{ error }}</InlineNotice>
  <div class="device-grid">
    <section v-for="door in data" :key="door.device_id" class="panel">
      <div class="panel-head">
        <div>
          <h2>{{ door.display_name || door.device_id }}</h2>
          <span v-if="door.display_name" class="subtext mono">{{ door.device_id }}</span>
        </div>
        <StatusBadge :tone="online(door) ? 'success' : 'neutral'">
          {{
            !connected
              ? '设备连接未知'
              : !door.enabled
                ? '设备未启用'
                : door.is_online
                  ? '设备在线'
                  : '设备离线'
          }}
        </StatusBadge>
      </div>
      <dl class="portal-facts">
        <div>
          <dt>相机</dt>
          <dd>{{ online(door) ? cameraState(door.camera_status) : '未知' }}</dd>
        </div>
        <div>
          <dt>{{ door.execution_mode === 'SIMULATED' ? '模拟锁' : '锁具' }}</dt>
          <dd>{{ online(door) ? lockState(door.reported_status) : '未知' }}</dd>
        </div>
        <div>
          <dt>执行器</dt>
          <dd>{{ online(door) ? actuatorLabels[door.actuator_status] : '未知' }}</dd>
        </div>
        <div>
          <dt>最后上报</dt>
          <dd>
            {{ serverTime(door.last_update) }}
            <template v-if="!online(door) && door.last_update">
              · {{ lockState(door.reported_status) }}
            </template>
          </dd>
        </div>
      </dl>
      <div class="panel-body button-group">
        <RouterLink
          v-if="door.enabled"
          class="button button--primary"
          :to="{ path: '/admin/demo', query: { device: door.device_id } }"
        >
          门口实况
        </RouterLink>
        <button class="button" @click="review(door)">最近通行</button>
        <button class="button" @click="edit(door)">修改名称</button>
      </div>
    </section>
  </div>
  <EmptyState v-if="!loading && !error && !data.length" title="暂无设备" icon="doors" />
  <AppDialog
    v-if="reviewing"
    :title="(reviewing.display_name || reviewing.device_id) + ' · 最近通行'"
    @close="reviewing = null"
  >
    <p v-if="history.loading.value" role="status">正在获取通行记录</p>
    <InlineNotice v-else-if="history.error.value" tone="danger">
      {{ history.error.value }}
      <button class="table-action" @click="history.load(reviewing.device_id)">重试</button>
    </InlineNotice>
    <ol v-else-if="history.data.value.length" class="portal-feed">
      <li v-for="item in history.data.value" :key="item.attempt_id" class="portal-row">
        <div class="row-content">
          <strong>{{ entryLabel(item) }}</strong>
          <p v-if="item.username || item.reason" class="subtext">
            {{ [item.username, entryReason(item.reason)].filter(Boolean).join(' · ') }}
          </p>
        </div>
        <time>{{ serverTime(item.time) }}</time>
      </li>
    </ol>
    <EmptyState v-else title="暂无通行记录" icon="clock" />
  </AppDialog>
  <AppDialog v-if="editing" title="修改设备名称" @close="!busy && (editing = null)">
    <form class="form-section" @submit.prevent="save">
      <div class="field">
        <label for="door-name">设备名称</label>
        <input id="door-name" v-model="name" maxlength="60" required />
      </div>
      <InlineNotice v-if="saveError" tone="danger">{{ saveError }}</InlineNotice>
      <button class="button button--primary" :disabled="busy || !name.trim()">保存</button>
    </form>
  </AppDialog>
</template>
