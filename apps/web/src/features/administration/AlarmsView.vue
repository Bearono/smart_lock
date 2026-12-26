<script setup lang="ts">
import type { Alarm, AlarmStatus } from '../../shared/api/records'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AlarmHistory from './AlarmHistory.vue'
import { alarmStatuses as labels } from './alarmStatuses'
import { alarm } from '../../shared/api/index.ts'
import { useVisibleRefresh } from '../../shared/lib/useVisibleRefresh'
import { useResource } from '../../shared/lib/useResource.ts'
import { errorMessage, serverTime, alarmLabel } from '../../shared/lib/presentation.js'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'
import StatusBadge from '../../shared/ui/StatusBadge.vue'
import AppDialog from '../../shared/ui/AppDialog.vue'
import PrivateSnapshot from '../camera/PrivateSnapshot.vue'
import PaginationBar from '../../shared/ui/PaginationBar.vue'
const page = ref(1)
const pageSize = 20
const route = useRoute()
const router = useRouter()
const deviceId = computed(() =>
  typeof route.query.device_id === 'string' ? route.query.device_id : ''
)
const search = ref('')
watch(
  deviceId,
  (value) => {
    search.value = value
  },
  { immediate: true }
)
function selectDoor(value: string) {
  search.value = value.trim()
  void router.replace({ query: { ...route.query, device_id: search.value || undefined } })
}
const filter = ref<AlarmStatus | ''>('pending'),
  note = ref(''),
  detail = ref<Alarm | null>(null),
  busy = ref(false),
  mutationError = ref('')
const emailStatus = ref('')
const acknowledgement = ref<'' | 'true' | 'false'>('')
const emailLabels: Record<string, string> = {
  pending: '等待发送',
  sending: '正在发送',
  untracked: '无投递记录',
  sent: '已发送',
  failed: '发送失败',
  disabled: '未启用'
}
const resource = useResource(
  () =>
    alarm.list({
      status: filter.value || undefined,
      limit: pageSize,
      page: page.value,
      device_id: deviceId.value || undefined,
      email_status: emailStatus.value || undefined,
      acknowledged: acknowledgement.value === '' ? undefined : acknowledgement.value === 'true'
    }),
  {
    items: [] as Alarm[],
    total: 0
  }
)
const { data, loading, error } = resource
const { stale, refresh } = useVisibleRefresh(
  resource,
  30000,
  () => page.value === 1 && !busy.value && !detail.value
)
watch(
  [filter, acknowledgement, emailStatus, deviceId],
  () => {
    page.value = 1
  },
  { flush: 'sync' }
)
watch([filter, acknowledgement, emailStatus, deviceId, page], () => {
  resource.reset()
  void refresh()
})
watch(data, ({ total }) => {
  const last = Math.max(1, Math.ceil(total / pageSize))
  if (!loading.value && !document.hidden && page.value > last) page.value = last
})
async function update(status: AlarmStatus | 'acknowledge') {
  if (busy.value || !detail.value) return
  busy.value = true
  mutationError.value = ''
  try {
    await alarm.update(detail.value, status, note.value)
    detail.value = null
    await refresh()
  } catch (failure) {
    if ((failure as { response?: { status?: number } })?.response?.status === 409) {
      detail.value = null
      await refresh()
    }
    mutationError.value = errorMessage(failure, '处理结果未确认，请刷新列表核查')
  } finally {
    busy.value = false
  }
}
function openDetail(item: Alarm) {
  note.value = ''
  detail.value = item
  mutationError.value = ''
}
</script>
<template>
  <PageHeading title="异常提醒">
    <button class="button" :disabled="loading" @click="refresh()">刷新报警</button>
  </PageHeading>
  <div class="stack">
    <InlineNotice v-if="!detail && mutationError" tone="warning">{{ mutationError }}</InlineNotice>
    <InlineNotice v-if="error" tone="danger">
      {{ error }}{{ data.items.length ? '。以下为上次获取的记录，请刷新后再处理。' : '' }}
    </InlineNotice>
    <section class="panel">
      <form class="filters" @submit.prevent="selectDoor(search)">
        <div class="field">
          <label for="alarm-status">处理状态</label>
          <select id="alarm-status" v-model="filter">
            <option value="">全部状态</option>
            <option value="pending">待处理</option>
            <option value="resolved">已解决</option>
            <option value="ignored">已忽略</option>
          </select>
        </div>
        <div class="field">
          <label for="alarm-ack">签收情况</label>
          <select id="alarm-ack" v-model="acknowledgement">
            <option value="">全部</option>
            <option value="false">未签收</option>
            <option value="true">已签收</option>
          </select>
        </div>
        <div class="field">
          <label for="alarm-email">邮件投递</label>
          <select id="alarm-email" v-model="emailStatus">
            <option value="">全部投递状态</option>
            <option v-for="(label, value) in emailLabels" :key="value" :value="value">
              {{ label }}
            </option>
          </select>
        </div>
        <div class="field">
          <label for="alarm-device">设备编号</label>
          <input
            id="alarm-device"
            v-model="search"
            type="search"
            placeholder="全部设备"
            pattern="[a-zA-Z0-9_\-]{1,50}"
            maxlength="50"
          />
        </div>
        <button class="button" type="submit">筛选</button>
        <button v-if="deviceId" class="table-action" type="button" @click="selectDoor('')">
          清除设备筛选
        </button>
      </form>
      <div v-if="loading" class="loading-line" />
      <div class="table-scroll">
        <table v-if="data.items.length" class="responsive-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>设备</th>
              <th>类型</th>
              <th>消息</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in data.items" :key="item.id">
              <td data-label="时间">{{ serverTime(item.time) }}</td>
              <td data-label="设备" class="mono">{{ item.device_id || '系统' }}</td>
              <td data-label="类型">{{ alarmLabel(item.type) }}</td>
              <td data-label="消息" style="max-width: 420px">{{ item.message }}</td>
              <td data-label="状态">
                <StatusBadge
                  :tone="
                    item.status === 'pending'
                      ? 'warning'
                      : item.status === 'resolved'
                        ? 'success'
                        : 'neutral'
                  "
                >
                  {{
                    item.status === 'pending' && item.acknowledged_at
                      ? '已签收 · 待处理'
                      : labels[item.status] || item.status
                  }}
                </StatusBadge>
                <span v-if="item.email_status === 'failed'" class="badge badge--danger">
                  邮件发送失败
                </span>
              </td>
              <td data-label="操作">
                <button class="table-action" :disabled="stale" @click="openDetail(item)">
                  查看与处理
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <EmptyState
          v-else
          :title="
            loading
              ? '正在加载报警'
              : error
                ? '报警加载失败'
                : !emailStatus && !deviceId && filter === 'pending'
                  ? '当前没有待处理报警'
                  : '暂无匹配报警'
          "
          icon="alarms"
        />
      </div>
      <PaginationBar
        v-if="data.total > pageSize"
        :page="page"
        :pages="Math.ceil(data.total / pageSize)"
        :total="data.total"
        :loading="loading"
        @change="page = $event"
      />
    </section>
  </div>
  <AppDialog v-if="detail" title="报警详情" @close="!busy && (detail = null)">
    <div class="stack">
      <div>
        <StatusBadge
          :tone="
            detail.status === 'pending'
              ? 'warning'
              : detail.status === 'resolved'
                ? 'success'
                : 'neutral'
          "
        >
          {{ labels[detail.status] || detail.status }}
        </StatusBadge>
      </div>
      <p class="alarm-message">{{ detail.message }}</p>
      <dl class="detail-list">
        <dt>设备编号</dt>
        <dd>{{ detail.device_id || '系统' }}</dd>
        <dt>类型</dt>
        <dd>{{ alarmLabel(detail.type) }}</dd>
        <dt>发生时间</dt>
        <dd>{{ serverTime(detail.time) }}</dd>
        <dt>签收人</dt>
        <dd>{{ detail.acknowledged_by || '未签收' }}</dd>
        <template v-if="detail.acknowledged_at">
          <dt>签收时间</dt>
          <dd>{{ serverTime(detail.acknowledged_at) }}</dd>
        </template>
        <dt>处理人</dt>
        <dd>{{ detail.handled_by || '尚未处理' }}</dd>
        <dt>处理时间</dt>
        <dd>{{ detail.handled_at ? serverTime(detail.handled_at) : '—' }}</dd>
        <dt>邮件通知</dt>
        <dd>{{ emailLabels[detail.email_status] || detail.email_status || '未提供' }}</dd>
        <template
          v-if="
            detail.email_attempts != null &&
            detail.email_max_attempts &&
            detail.email_status !== 'disabled'
          "
        >
          <dt>投递尝试</dt>
          <dd>{{ detail.email_attempts }} / {{ detail.email_max_attempts }} 次</dd>
        </template>
        <template v-if="detail.email_retry_at">
          <dt>计划重试</dt>
          <dd>{{ serverTime(detail.email_retry_at) }}</dd>
        </template>
      </dl>
      <PrivateSnapshot v-if="detail.snapshot" :path="detail.snapshot" title="报警快照" />
      <div class="field">
        <label for="alarm-note">处理备注（选填）</label>
        <input
          id="alarm-note"
          v-model="note"
          maxlength="200"
          placeholder="请勿填写口令或个人信息"
          :disabled="busy"
        />
      </div>
      <InlineNotice v-if="mutationError" tone="danger">{{ mutationError }}</InlineNotice>
      <div class="button-group">
        <button
          v-if="detail.status === 'pending' && !detail.acknowledged_at"
          class="button"
          :disabled="busy"
          @click="update('acknowledge')"
        >
          签收报警
        </button>
        <button
          v-if="detail.status !== 'resolved'"
          class="button button--primary"
          :disabled="busy"
          @click="update('resolved')"
        >
          标记已解决
        </button>
        <button
          v-if="detail.status !== 'ignored'"
          class="button"
          :disabled="busy"
          @click="update('ignored')"
        >
          忽略此报警
        </button>
        <button
          v-if="detail.status !== 'pending'"
          class="button"
          :disabled="busy"
          @click="update('pending')"
        >
          重新待处理
        </button>
      </div>
      <AlarmHistory :key="detail.id" :alarm-id="detail.id" :revision="detail.revision" />
    </div>
  </AppDialog>
</template>
