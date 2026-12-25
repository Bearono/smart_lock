<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { account } from '../../shared/lib/account'
import { lock } from '../../shared/api'
import { portal, type Entry } from '../../shared/api/portal'
import type { Activity } from '../../shared/api/records'
import { entryLabel, entryReason } from '../../shared/lib/passage'
import { actionLabel, serverTime } from '../../shared/lib/presentation'
import { useResource } from '../../shared/lib/useResource'
import PageHeading from '../../shared/ui/PageHeading.vue'
import PaginationBar from '../../shared/ui/PaginationBar.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'

const isAdmin = computed(() => account.role === 'admin'),
  tab = ref('entries'),
  page = ref(1)
const events = useResource<{ items: Entry[]; total: number }>(
  () => portal.entries(isAdmin.value, page.value),
  { items: [], total: 0 }
)
const audit = useResource<{ data: Activity[]; total: number }>(
  () => lock.getHistory(page.value, 20),
  { data: [], total: 0 }
)
const resource = computed(() => (tab.value === 'entries' ? events : audit))
const total = computed(() => resource.value.data.value.total)
function load() {
  return resource.value.load()
}
function switchTab(value: string) {
  tab.value = value
  page.value = 1
}
watch(
  [tab, page],
  () => {
    events.data.value = { items: [], total: 0 }
    audit.data.value = { data: [], total: 0 }
    load()
  },
  { immediate: true }
)
</script>
<template>
  <PageHeading :title="isAdmin ? '事件记录' : '我的记录'">
    <button class="button" :disabled="resource.loading.value" @click="load">刷新记录</button>
  </PageHeading>
  <section class="panel">
    <div v-if="isAdmin" class="tabs" aria-label="事件类型">
      <button
        v-for="[value, label] in [
          ['entries', '门口通行'],
          ['audit', '操作审计']
        ]"
        :key="value"
        class="tab"
        :class="{ 'tab--active': tab === value }"
        :aria-pressed="tab === value"
        @click="switchTab(value)"
      >
        {{ label }}
      </button>
    </div>
    <InlineNotice v-if="resource.error.value" tone="danger">
      {{ resource.error.value }}
    </InlineNotice>
    <div
      v-if="resource.loading.value"
      class="loading-line"
      role="status"
      aria-label="正在加载记录"
    />
    <ol v-if="tab === 'entries' && events.data.value.items.length" class="portal-feed">
      <li
        v-for="entry in events.data.value.items"
        :key="[entry.device_id, entry.attempt_id].join(':')"
        class="portal-row"
      >
        <div class="row-content">
          <h3>{{ entryLabel(entry) }}</h3>
          <p class="subtext">
            {{ entry.device_id }}
            <template v-if="isAdmin && entry.username">· {{ entry.username }}</template>
            <template v-if="entry.reason">· {{ entryReason(entry.reason) }}</template>
          </p>
        </div>
        <time>{{ serverTime(entry.time) }}</time>
      </li>
    </ol>
    <ol v-else-if="tab === 'audit' && audit.data.value.data.length" class="portal-feed">
      <li v-for="item in audit.data.value.data" :key="item.id" class="portal-row">
        <div class="row-content">
          <h3>{{ actionLabel(item.action) }}</h3>
          <p class="subtext">
            {{ item.username || '系统' }}
            <template v-if="item.device_id">· {{ item.device_id }}</template>
          </p>
        </div>
        <time>{{ serverTime(item.timestamp) }}</time>
      </li>
    </ol>
    <EmptyState
      v-else-if="!resource.loading.value && !resource.error.value"
      :title="tab === 'entries' ? '暂无通行记录' : '暂无操作记录'"
    />
    <PaginationBar
      v-if="total > 20"
      :page="page"
      :pages="Math.ceil(total / 20)"
      :total="total"
      :loading="resource.loading.value"
      @change="page = $event"
    />
  </section>
</template>
