<script setup lang="ts">
import { computed, ref } from 'vue'
import { useVisibleRefresh } from '../../shared/lib/useVisibleRefresh'
import { deviceHealth } from './deviceHealth'
import AppIcon from '../../shared/ui/AppIcon.vue'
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
const devices = useResource(device.getStatus, [])
const { data, loading, error } = devices
const reviewing = ref<Device | null>(null)
const history = useResource<Entry[], [string]>(
  async (id) => ({ data: (await portal.entries(true, 1, 5, id)).data.items }),
  []
)
function review(door: Device) {
  history.reset()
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
    await refresh()
  } catch (e) {
    saveError.value = errorMessage(e, '未能保存设备名称')
  } finally {
    busy.value = false
  }
}
const { stale, refresh } = useVisibleRefresh(devices, 5000)
const keyword = ref('')
const filter = ref<'all' | 'online' | 'attention'>('all')
const doors = computed(() =>
  data.value.map((door) => ({ door, health: deviceHealth(door, stale.value) }))
)
const options = computed(
  () =>
    [
      { id: 'all', title: '全部', count: doors.value.length },
      {
        id: 'online',
        title: '在线',
        count: doors.value.filter(({ health }) => health.online).length
      },
      {
        id: 'attention',
        title: '需关注',
        count: doors.value.filter(({ health }) => health.attention).length
      }
    ] as const
)
const matches = computed(() => {
  const term = keyword.value.trim().toLowerCase()
  return doors.value.filter(
    ({ door, health }) =>
      (stale.value || filter.value === 'all' || health[filter.value]) &&
      [door.device_id, door.display_name].some((part) => part?.toLowerCase().includes(term))
  )
})
function clearFilters() {
  keyword.value = ''
  filter.value = 'all'
}
</script>
<template>
  <PageHeading title="设备">
    <button class="button" :disabled="loading" @click="refresh">
      <AppIcon name="refresh" :size="16" />
      刷新
    </button>
  </PageHeading>
  <div class="stack">
    <InlineNotice v-if="error" tone="danger">
      {{ error }}。连接状态待确认，已暂停按状态筛选。
    </InlineNotice>
    <div v-if="data.length" class="device-tools">
      <div v-glass class="device-filters" role="group" aria-label="设备状态">
        <button
          v-for="option in options"
          :key="option.id"
          :aria-pressed="filter === option.id"
          :disabled="stale && option.id !== 'all'"
          @click="filter = option.id"
        >
          {{ option.title }}
          <strong>{{ stale ? '—' : option.count }}</strong>
        </button>
      </div>
      <label class="device-search">
        <AppIcon name="search" :size="18" />
        <input
          v-model="keyword"
          aria-label="搜索设备"
          type="search"
          placeholder="搜索名称或设备编号"
          maxlength="60"
        />
      </label>
    </div>
    <span class="sr-only" role="status">
      {{ stale ? '' : '匹配 ' + matches.length + ' 台设备' }}
    </span>
    <div v-if="matches.length" class="device-grid">
      <section v-for="{ door, health } in matches" :key="door.device_id" class="panel device-card">
        <div class="panel-head">
          <div>
            <h2>{{ door.display_name || door.device_id }}</h2>
            <span v-if="door.display_name" class="subtext mono">{{ door.device_id }}</span>
          </div>
          <StatusBadge :tone="health.tone">{{ health.label }}</StatusBadge>
        </div>
        <dl class="portal-facts">
          <div>
            <dt>相机</dt>
            <dd>{{ health.online ? cameraState(door.camera_status) : '未知' }}</dd>
          </div>
          <div>
            <dt>
              {{
                !health.online || door.execution_mode === 'UNKNOWN'
                  ? '锁舌'
                  : door.execution_mode === 'SIMULATED'
                    ? '模拟锁'
                    : '实体锁'
              }}
            </dt>
            <dd>{{ health.online ? lockState(door.reported_status) : '未知' }}</dd>
          </div>
          <div>
            <dt>执行器</dt>
            <dd>{{ health.online ? actuatorLabels[door.actuator_status] : '未知' }}</dd>
          </div>
        </dl>
        <div class="device-details">
          <p v-if="health.issues.length" class="device-warning">{{ health.issues.join(' · ') }}</p>
          <p v-if="door.last_update" class="subtext">
            最后上报
            <time :datetime="door.last_update">{{ serverTime(door.last_update) }}</time>
          </p>
          <p v-else class="subtext">暂无心跳记录</p>
          <p v-if="health.online && door.battery !== null" class="subtext">
            剩余电量 {{ door.battery }}%
          </p>
        </div>
        <div class="device-actions">
          <RouterLink
            v-if="door.enabled"
            class="button button--primary"
            :to="{ path: '/admin/demo', query: { device: door.device_id } }"
          >
            门口实况
          </RouterLink>
          <button class="table-action" @click="review(door)">最近通行</button>
          <RouterLink
            class="table-action"
            :to="{ path: '/admin/alerts', query: { device_id: door.device_id } }"
          >
            报警
          </RouterLink>
          <button class="icon-button" aria-label="修改名称" title="修改名称" @click="edit(door)">
            <AppIcon name="edit" :size="17" />
          </button>
        </div>
      </section>
    </div>
    <EmptyState v-else-if="data.length" title="未找到匹配的设备" icon="search">
      <button class="table-action" @click="clearFilters">清除筛选</button>
    </EmptyState>
    <p v-else-if="loading && !error" role="status">正在获取设备状态</p>
    <EmptyState v-else-if="!error" title="暂无设备" icon="doors" />
  </div>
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
