<script setup lang="ts">
import { onMounted, shallowRef } from 'vue'
import { alarm } from '../../shared/api'
import type { AlarmHistory, AlarmTransition } from '../../shared/api/records'
import { useResource } from '../../shared/lib/useResource'
import { serverTime } from '../../shared/lib/presentation'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import { alarmStatuses } from './alarmStatuses'

const props = defineProps<{ alarmId: number; revision: number }>()
const rows = shallowRef<AlarmTransition[]>([])
const history = useResource<AlarmHistory, [number, number?]>(alarm.history, {
  items: [],
  next_before: null
})
const { data, loading, error } = history
async function more() {
  if (loading.value) return
  const page = await history.load(props.alarmId, data.value.next_before ?? undefined)
  if (page) rows.value = rows.value.concat(page.items)
}
onMounted(more)
</script>
<template>
  <section aria-label="处理记录" class="stack stack--small">
    <h3>处理记录</h3>
    <InlineNotice v-if="rows[0] && rows[0].revision !== revision" tone="warning">
      这条报警已有更新，请关闭详情并刷新列表。
    </InlineNotice>
    <ol v-if="rows.length" class="alarm-timeline">
      <li v-for="item in rows" :key="item.revision">
        <strong v-if="item.event === 'acknowledge'">签收报警</strong>
        <strong v-else>
          {{ alarmStatuses[item.from_status] }} → {{ alarmStatuses[item.to_status] }}
        </strong>
        <p class="subtext">
          {{ item.actor }}
          <time :datetime="item.changed_at">{{ serverTime(item.changed_at) }}</time>
        </p>
        <p v-if="item.note">{{ item.note }}</p>
      </li>
    </ol>
    <p v-if="loading" role="status" class="subtext">正在读取处理记录</p>
    <InlineNotice v-else-if="error" tone="danger">
      {{ error }}
      <button class="table-action" @click="more">重试</button>
    </InlineNotice>
    <button v-else-if="data.next_before" class="table-action" @click="more">加载更早的记录</button>
    <p v-else-if="!rows.length" class="subtext">暂无状态变更记录</p>
  </section>
</template>
