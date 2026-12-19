<script setup lang="ts">
import { onMounted } from 'vue'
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
      alarm.list('pending', 1)
    ])
    return {
      data: {
        pending: pending.data.length as number,
        doors: doors.data as Device[],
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
const { data, loading, error } = summary
onMounted(summary.load)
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
      <button class="table-action" @click="summary.load()">重试</button>
    </InlineNotice>
    <section class="metric-grid" aria-label="工作台统计">
      <RouterLink to="/admin/residents?status=pending" class="panel metric-card">
        <span>
          <AppIcon name="users" />
          待审批住户
        </span>
        <strong>{{ loading || error ? '—' : data.pending }}</strong>
      </RouterLink>
      <RouterLink to="/admin/devices" class="panel metric-card">
        <span>
          <AppIcon name="doors" />
          在线设备
        </span>
        <strong>
          {{ loading || error ? '—' : data.doors.filter((d) => d.is_online).length }}
          <small>/ {{ loading || error ? '—' : data.doors.length }}</small>
        </strong>
      </RouterLink>
      <RouterLink to="/admin/alerts" class="panel metric-card">
        <span>
          <AppIcon name="alarms" />
          待处理异常
        </span>
        <strong>{{ loading || error ? '—' : data.alerts }}</strong>
      </RouterLink>
    </section>
    <section class="panel">
      <div class="panel-head">
        <h2>人脸登记申请</h2>
        <RouterLink to="/admin/residents">管理住户</RouterLink>
      </div>
      <RouterLink
        v-for="item in data.enroll"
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
        v-if="!loading && !error && !data.enroll.length"
        title="暂无待处理的登记申请"
        icon="check"
      />
    </section>
    <div class="utility-links">
      <RouterLink to="/admin/evidence">安全证据</RouterLink>
    </div>
  </div>
</template>
