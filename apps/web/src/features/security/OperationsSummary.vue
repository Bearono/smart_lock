<script setup lang="ts">
import type { Operations } from '../../shared/api/records'
import { serverTime } from '../../shared/lib/presentation.js'

defineProps<{ stats: Operations; observedAt: string }>()
</script>

<template>
  <section class="panel" aria-label="运行概况">
    <div class="panel-head">
      <div>
        <h2>运行概况</h2>
        <p class="subtext">采集于 {{ serverTime(observedAt) }} · 每 30 秒更新</p>
      </div>
    </div>
    <div class="readings">
      <article>
        <RouterLink to="/admin/devices">设备连接</RouterLink>
        <strong>{{ stats.devices_online }} 台在线，{{ stats.devices_offline }} 台离线</strong>
        <span>
          从未上报 {{ stats.devices_never_seen }} · 时钟异常 {{ stats.devices_clock_skew }} · 停用
          {{ stats.devices_disabled }}
        </span>
      </article>
      <article>
        <RouterLink to="/admin/alerts">报警处置</RouterLink>
        <strong>
          {{ stats.alarms_pending }} 条待处理，{{ stats.alarms_unacknowledged }} 条未签收
        </strong>
        <span v-if="stats.alarms_pending">
          最早一条已等待 {{ Math.floor(stats.oldest_pending_alarm_age_seconds / 60) }} 分钟
        </span>
        <span v-else>当前没有待处理报警</span>
      </article>
      <article>
        <h3>报警邮件</h3>
        <strong>{{ stats.mail_ready }} 封待发，{{ stats.mail_sending }} 封发送中</strong>
        <span>
          等待重试 {{ stats.mail_delayed }} · 发送超时可重试 {{ stats.mail_abandoned }} · 已失败
          {{ stats.mail_failed }}
        </span>
      </article>
      <article>
        <h3>门锁命令</h3>
        <strong>
          {{ stats.commands_pending }} 条待回执，{{ stats.commands_overdue }} 条已过期未更新
        </strong>
        <span v-if="stats.receipts_5m">
          过去 5 分钟收到 {{ stats.receipts_5m }} 条回执，失败或未确认
          {{ stats.receipt_errors_5m }} 条，最长耗时 {{ stats.max_receipt_delay_5m_seconds }} 秒
        </span>
        <span v-else>过去 5 分钟暂无回执</span>
      </article>
    </div>
  </section>
</template>

<style scoped>
.readings {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 22rem), 1fr));
  gap: 24px 32px;
  padding: 4px 24px 24px;
}
article {
  display: grid;
  align-content: start;
  gap: 6px;
  font-variant-numeric: tabular-nums;
}
article > :first-child {
  font-size: 14px;
  font-weight: 550;
  justify-self: start;
}
strong {
  font-size: clamp(17px, 1.6vw, 20px);
  font-weight: 600;
}
span {
  color: var(--muted);
  font-size: 13px;
}
</style>
