<script setup lang="ts">
import { onMounted } from 'vue'
import { portal, type Entry, type Overview } from '../../shared/api/portal'
import { useResource } from '../../shared/lib/useResource'
import { entryLabel, enrollmentSummary } from '../../shared/lib/passage'
import { serverTime } from '../../shared/lib/presentation'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'
import AppIcon from '../../shared/ui/AppIcon.vue'
import StatusBadge from '../../shared/ui/StatusBadge.vue'
const overview = useResource<Overview>(portal.overview, { doors: [], pending_request: false })
const last = useResource<Entry[]>(
  async () => ({ data: (await portal.entries(false, 1, 1)).data.items }),
  []
)
function refresh() {
  return Promise.all([overview.load(), last.load()])
}
onMounted(refresh)
</script>
<template>
  <PageHeading title="我的通行">
    <button v-glass class="icon-button" aria-label="刷新通行资格" @click="refresh">
      <AppIcon name="refresh" />
    </button>
  </PageHeading>
  <div class="stack">
    <InlineNotice v-if="overview.error.value" tone="danger">
      {{ overview.error.value }}
    </InlineNotice>
    <section class="panel">
      <div class="panel-head">
        <h2>我的门</h2>
        <RouterLink to="/resident/profile">人脸登记</RouterLink>
      </div>
      <div
        v-if="overview.loading.value"
        class="loading-line"
        role="status"
        aria-label="正在读取通行资格"
      />
      <article
        v-for="door in overview.data.value.doors"
        :key="door.device_id"
        class="portal-row grant-card"
      >
        <span class="portal-icon"><AppIcon name="doors" :size="27" /></span>
        <div class="row-content">
          <h3>{{ door.display_name || door.device_id }}</h3>
          <p class="subtext">
            {{ enrollmentSummary(door) }}
          </p>
        </div>
        <StatusBadge :tone="door.locked ? 'warning' : door.granted ? 'success' : 'neutral'">
          {{
            door.enabled === false
              ? '设备未启用'
              : door.locked
                ? '认证已锁定'
                : door.granted
                  ? '已授权'
                  : '未授权'
          }}
        </StatusBadge>
      </article>
      <EmptyState
        v-if="!overview.loading.value && !overview.error.value && !overview.data.value.doors.length"
        title="尚未分配通行门"
        icon="doors"
      >
        <RouterLink to="/resident/profile">
          {{ overview.data.value.pending_request ? '查看登记申请' : '申请人脸登记' }}
        </RouterLink>
      </EmptyState>
    </section>
    <section class="panel">
      <div class="panel-head">
        <h2>最近通行</h2>
        <RouterLink to="/resident/records">全部记录</RouterLink>
      </div>
      <InlineNotice v-if="last.error.value" tone="danger">{{ last.error.value }}</InlineNotice>
      <div
        v-for="entry in last.data.value"
        :key="[entry.device_id, entry.attempt_id].join(':')"
        class="portal-row"
      >
        <span class="portal-icon"><AppIcon name="clock" /></span>
        <div class="row-content">
          <h3>{{ entryLabel(entry) }}</h3>
          <p class="subtext">
            {{
              overview.data.value.doors.find((d) => d.device_id === entry.device_id)
                ?.display_name || entry.device_id
            }}
            · {{ serverTime(entry.time) }}
          </p>
        </div>
      </div>
      <EmptyState
        v-if="!last.loading.value && !last.error.value && !last.data.value.length"
        title="暂无通行记录"
        icon="clock"
      />
    </section>
  </div>
</template>
