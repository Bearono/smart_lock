<script setup lang="ts">
import { computed } from 'vue'
import { deviceHealth } from './deviceHealth'
import StatusBadge from '../../shared/ui/StatusBadge.vue'
import { useVisibleRefresh } from '../../shared/lib/useVisibleRefresh'
import { admin, device, alarm } from '../../shared/api'
import type { Device } from '../../shared/api/contracts'
import { portal } from '../../shared/api/portal'
import { useResource } from '../../shared/lib/useResource'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
import AppIcon from '../../shared/ui/AppIcon.vue'
import EmptyState from '../../shared/ui/EmptyState.vue'
const summary = useResource(
  async () => {
    const [pending, doors, enroll, alerts] = await Promise.all([
      admin.listUsers('pending'),
      device.getStatus(),
      portal.enrollments(),
      alarm.list({ status: 'pending', limit: 1 })
    ])
    return {
      data: {
        pending: pending.data.length as number,
        doors: doors.data,
        enroll: enroll.data.items.filter((item) =>
          ['requested', 'activating'].includes(item.status)
        ),
        alerts: alerts.data.total
      }
    }
  },
  {
    pending: 0,
    doors: [] as Device[],
    enroll: [] as import('../../shared/api/portal').Enrollment[],
    alerts: 0
  }
)
const { data, error } = summary
const { stale, refresh } = useVisibleRefresh(summary, 30000)
const overview = computed(() => {
  if (stale.value || error.value) return []
  return data.value.doors
    .map((door) => ({ door, health: deviceHealth(door) }))
    .sort((a, b) => Number(b.health.attention) - Number(a.health.attention))
    .slice(0, 4)
})
</script>
<template>
  <PageHeading title="工作台">
    <RouterLink class="button button--primary" to="/admin/demo">
      <AppIcon name="camera" :size="17" />
      门口实况
    </RouterLink>
  </PageHeading>
  <div class="stack">
    <InlineNotice v-if="error" tone="danger">
      {{ error }}
      <button class="table-action" @click="refresh()">重试</button>
    </InlineNotice>
    <section class="metric-grid" aria-label="工作台统计">
      <RouterLink to="/admin/residents?status=pending" class="panel metric-card">
        <span>
          <AppIcon name="users" />
          待审批住户
        </span>
        <strong>{{ stale || error ? '—' : data.pending }}</strong>
      </RouterLink>
      <RouterLink to="/admin/devices" class="panel metric-card metric-card--devices">
        <span>
          <AppIcon name="doors" />
          在线设备
        </span>
        <strong>
          {{ stale || error ? '—' : data.doors.filter((d) => d.is_online).length }}
          <small>/ {{ stale || error ? '—' : data.doors.length }}</small>
        </strong>
      </RouterLink>
      <RouterLink to="/admin/alerts" class="panel metric-card metric-card--alerts">
        <span>
          <AppIcon name="alarms" />
          待处理异常
        </span>
        <strong>{{ stale || error ? '—' : data.alerts }}</strong>
      </RouterLink>
    </section>
    <div class="overview-grid">
      <section class="panel">
        <div class="panel-head">
          <h2>门锁概览</h2>
          <RouterLink to="/admin/devices">全部设备</RouterLink>
        </div>
        <RouterLink
          v-for="{ door, health } in overview"
          :key="door.device_id"
          class="portal-row"
          :to="{ path: '/admin/demo', query: { device: door.device_id } }"
        >
          <span class="portal-icon"><AppIcon name="doors" /></span>
          <div class="row-content">
            <h3>{{ door.display_name || door.device_id }}</h3>
            <span class="subtext">
              {{ health.issues[0] || (door.display_name ? door.device_id : '查看实况') }}
            </span>
          </div>
          <StatusBadge :tone="health.tone">{{ health.label }}</StatusBadge>
          <AppIcon name="chevron" :size="16" />
        </RouterLink>
        <EmptyState v-if="!stale && !error && !overview.length" title="尚未接入设备" icon="doors" />
      </section>
      <section class="panel">
        <div class="panel-head">
          <h2>人脸登记申请</h2>
          <RouterLink to="/admin/residents">管理住户</RouterLink>
        </div>
        <RouterLink
          v-for="item in stale ? [] : data.enroll"
          :key="item.user_id + ':' + item.device_id"
          class="portal-row"
          :to="{
            path: '/admin/residents',
            query: { user_id: item.user_id, device_id: item.device_id || undefined }
          }"
        >
          <span class="portal-icon"><AppIcon name="users" /></span>
          <div class="row-content">
            <h3>{{ item.username }}</h3>
            <span class="subtext">
              {{ item.display_name || item.device_id || '待分配设备'
              }}{{ item.status === 'activating' ? ' · 待确认激活' : '' }}
            </span>
          </div>
          <AppIcon name="chevron" />
        </RouterLink>
        <EmptyState
          v-if="!stale && !error && !data.enroll.length"
          title="暂无待处理的登记申请"
          icon="check"
        />
      </section>
    </div>
    <div class="utility-links">
      <RouterLink to="/admin/evidence">安全证据</RouterLink>
    </div>
  </div>
</template>
