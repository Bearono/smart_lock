<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { liveReading } from './liveReading'
import { useRoute } from 'vue-router'
import { device } from '../../shared/api'
import type { Device } from '../../shared/api/contracts'
import { portal, type Entry, type Observation } from '../../shared/api/portal'
import { useResource } from '../../shared/lib/useResource'
import { entryLabel, entryReason } from '../../shared/lib/passage'
import { serverTime, lockState } from '../../shared/lib/presentation'
import AppIcon from '../../shared/ui/AppIcon.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'

const route = useRoute(),
  container = ref<HTMLElement | null>(null),
  selected = ref(''),
  full = ref(false),
  fullError = ref('')
const devices = useResource<Device[]>(
  async () => ({
    data: (await device.getStatus()).data.filter((door) => door.enabled)
  }),
  []
)
const visible = ref(!document.hidden),
  frame = ref(''),
  frameTime = ref(''),
  previewError = ref(''),
  stateError = ref(''),
  eventError = ref('')
const state = ref<Observation | null>(null),
  events = ref<Entry[]>([])
const stages: Record<string, string> = {
  waiting: '等待入镜',
  verifying: '正在验证',
  authorized: '通行已授权',
  denied: '通行未获准',
  enrolling: '现场登记中',
  diagnostic: '相机联调 · 自动通行已暂停',
  awaiting_departure: '请离开画面一秒后重新入镜',
  unavailable: '设备不可用',
  offline: '设备离线'
}
const observed = computed(() => state.value?.reported_status || 'UNKNOWN')
function visibility() {
  visible.value = !document.hidden
}
function fsChanged() {
  full.value = !!document.fullscreenElement
}
async function toggleFull() {
  fullError.value = ''
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await container.value?.requestFullscreen()
  } catch {
    fullError.value = '当前浏览器无法进入全屏'
  }
}
function clearFrame() {
  if (frame.value) URL.revokeObjectURL(frame.value)
  frame.value = ''
}
watch([selected, visible], ([id, active], _, cleanup) => {
  clearFrame()
  frameTime.value = ''
  state.value = null
  events.value = []
  previewError.value = ''
  stateError.value = ''
  eventError.value = ''
  if (!id || !active) return
  const controller = new AbortController(),
    signal = controller.signal
  const timers = new Set<ReturnType<typeof setTimeout>>()
  let sequence = ''
  const camera = liveReading(signal, () => {
    clearFrame()
    previewError.value = '实时画面已中断'
  })
  const bolt = liveReading(signal, () => {
    state.value = null
    stateError.value = '设备反馈已中断'
  })
  function repeat(task: () => Promise<void>, interval: number) {
    async function tick() {
      await task()
      if (!signal.aborted) {
        const timer = setTimeout(() => {
          timers.delete(timer)
          void tick()
        }, interval)
        timers.add(timer)
      }
    }
    void tick()
  }
  repeat(async () => {
    const started = performance.now()
    let candidate = ''
    try {
      const res = await portal.preview(id, signal)
      if (signal.aborted) return
      const next = String(res.headers['x-frame-sequence'] ?? '')
      const timestamp = Number(res.headers['x-captured-at'])
      if (
        !/^\d+$/.test(next) ||
        !Number.isFinite(timestamp) ||
        timestamp <= 0 ||
        !(res.data instanceof Blob) ||
        res.data.type.split(';')[0] !== 'image/jpeg'
      )
        throw new Error('Invalid frame')
      if (next === sequence) return
      const captured = new Date(timestamp * 1000).toISOString()
      candidate = URL.createObjectURL(res.data)
      const image = new Image()
      image.src = candidate
      await image.decode()
      if (!camera.accept(next, res.headers['x-observation-ttl-ms'], started)) return
      sequence = next
      clearFrame()
      frame.value = candidate
      candidate = ''
      frameTime.value = captured
      previewError.value = ''
    } catch {
      camera.expire()
    } finally {
      if (candidate) URL.revokeObjectURL(candidate)
    }
  }, 500)
  repeat(async () => {
    const started = performance.now()
    try {
      const { data, headers } = await portal.demo(id, signal)
      if (
        data.device_id !== id ||
        !['LOCKED', 'UNLOCKED', 'UNKNOWN'].includes(data.reported_status) ||
        !Number.isFinite(Date.parse(data.observed_at))
      )
        throw new Error('Invalid observation')
      if (bolt.accept(data.observed_at, headers['x-observation-ttl-ms'], started)) {
        state.value = data
        stateError.value = ''
      }
    } catch {
      bolt.expire()
    }
  }, 900)
  repeat(async () => {
    try {
      const res = await portal.entries(true, 1, 3, id, signal)
      if (!signal.aborted) {
        events.value = res.data.items
        eventError.value = ''
      }
    } catch {
      if (!signal.aborted) eventError.value = '事件更新已中断'
    }
  }, 1100)
  cleanup(() => {
    controller.abort()
    timers.forEach(clearTimeout)
    clearFrame()
  })
})
watch(
  () => route.query.device,
  () => {
    selected.value = ''
    void refreshDevices()
  }
)
onMounted(async () => {
  document.addEventListener('visibilitychange', visibility)
  document.addEventListener('fullscreenchange', fsChanged)
  await refreshDevices()
})
async function refreshDevices() {
  const list = await devices.load()
  if (!list) return
  const requested = selected.value || route.query.device
  selected.value =
    list.find((door) => door.device_id === requested)?.device_id ||
    (requested ? '' : list[0]?.device_id || '')
}
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', visibility)
  document.removeEventListener('fullscreenchange', fsChanged)
})
</script>
<template>
  <div ref="container" class="live-workspace">
    <header class="page-heading">
      <h1>门口实况</h1>
      <div class="heading-actions">
        <button
          v-if="!selected || devices.error.value"
          class="button"
          :disabled="devices.loading.value"
          @click="refreshDevices"
        >
          刷新设备
        </button>
        <select v-if="devices.data.value.length" v-model="selected" aria-label="查看设备">
          <option v-if="!selected" disabled value="">请选择设备</option>
          <option v-for="item in devices.data.value" :key="item.device_id" :value="item.device_id">
            {{ item.display_name || item.device_id }}
          </option>
        </select>
        <button class="button" @click="toggleFull">{{ full ? '退出全屏' : '全屏' }}</button>
      </div>
    </header>
    <InlineNotice v-if="devices.error.value || fullError" tone="danger">
      {{ devices.error.value || fullError }}
    </InlineNotice>
    <EmptyState
      v-if="!devices.loading.value && !devices.error.value && !selected"
      :title="devices.data.value.length ? '指定设备不可用，请选择其他设备' : '暂无可查看的设备'"
      icon="camera"
    />
    <template v-if="selected">
      <div class="live-grid">
        <section class="panel">
          <div class="panel-head">
            <h2>门前画面</h2>
            <span>{{ stages[state?.stage || ''] || '等待设备' }}</span>
          </div>
          <div class="live-frame">
            <img v-if="frame" :src="frame" alt="门口实时画面" />
            <div v-else role="status">
              <AppIcon name="camera" :size="36" />
              <p>{{ previewError || '正在连接相机' }}</p>
            </div>
          </div>
          <p v-if="frameTime" class="last-frame">
            {{ frame ? '采集时间' : '最后画面' }} · {{ serverTime(frameTime) }}
          </p>
        </section>
        <section class="panel live-lock" :data-bolt="observed">
          <div class="panel-head">
            <h2>{{ state?.execution_mode === 'SIMULATED' ? '模拟锁' : '锁具反馈' }}</h2>
            <AppIcon name="shield" />
          </div>
          <div class="bolt-stage" aria-hidden="true">
            <div class="strike" />
            <div class="bolt-rod" />
            <div class="bolt-case"><i /></div>
          </div>
          <div class="live-result" aria-live="polite">
            <h2>{{ lockState(observed) }}</h2>
            <p>{{ stateError || (state ? serverTime(state.observed_at) : '等待设备反馈') }}</p>
          </div>
        </section>
      </div>
      <section class="panel">
        <div class="panel-head"><h2>通行事件</h2></div>
        <InlineNotice v-if="eventError" tone="danger">{{ eventError }}</InlineNotice>
        <ol v-if="events.length" class="portal-feed">
          <li
            v-for="entry in events"
            :key="[entry.device_id, entry.attempt_id].join(':')"
            class="portal-row"
          >
            <span class="portal-icon">
              <AppIcon :name="entry.status === 'executed' ? 'check' : 'clock'" />
            </span>
            <div class="row-content">
              <strong>{{ entryLabel(entry) }}</strong>
              <p v-if="entry.username || entry.reason" class="subtext">
                {{ [entry.username, entryReason(entry.reason)].filter(Boolean).join(' · ') }}
              </p>
            </div>
            <time>{{ serverTime(entry.time) }}</time>
          </li>
        </ol>
        <p v-else-if="!eventError" class="panel-body subtext">等待通行事件</p>
      </section>
    </template>
  </div>
</template>
