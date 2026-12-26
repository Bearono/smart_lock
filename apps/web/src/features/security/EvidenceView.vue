<script setup lang="ts">
import { useVisibleRefresh } from '../../shared/lib/useVisibleRefresh'
import { serverTime } from '../../shared/lib/presentation.js'
import OperationsSummary from './OperationsSummary.vue'
import type { Evidence } from '../../shared/api/records'
import { admin } from '../../shared/api/index.ts'
import { useResource } from '../../shared/lib/useResource.ts'
import PageHeading from '../../shared/ui/PageHeading.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
const resource = useResource<Evidence | null>(admin.evidence, null)
const { data, loading, error } = resource
const verificationLabels = {
  passed: '当前版本的软件检查已通过',
  failed: '本轮软件检查未通过',
  running: '本轮检查尚无最终结果',
  mismatch: '这份报告对应其他版本',
  unidentified: '当前服务缺少构建标识，无法核对版本',
  invalid: '报告损坏，无法读取',
  missing: '暂无软件检查报告'
}
const { stale, refresh } = useVisibleRefresh(resource, 30000)
</script>
<template>
  <PageHeading title="安全证据">
    <button class="button" :disabled="loading" @click="refresh">刷新</button>
  </PageHeading>
  <InlineNotice v-if="error" tone="warning">{{ error }}</InlineNotice>
  <div v-if="data && !stale && !error" class="stack">
    <OperationsSummary
      v-if="data.operations"
      :stats="data.operations"
      :observed-at="data.observed_at"
    />
    <section class="panel">
      <div class="panel-head"><h3>离线软件验收报告</h3></div>
      <p class="panel-body" role="status">{{ verificationLabels[data.verification_status] }}</p>
      <div v-if="data.verification" class="panel-body stack">
        <dl class="detail-list">
          <dt>生成时间</dt>
          <dd>{{ serverTime(data.verification.created_at) }}</dd>
          <dt>环境</dt>
          <dd>{{ data.verification.environment }}</dd>
          <dt>Git 基线</dt>
          <dd class="mono">{{ data.verification.git_sha }}</dd>
          <dt>源码摘要</dt>
          <dd class="mono">{{ data.verification.source_digest }}</dd>
          <dt>验证范围</dt>
          <dd>{{ data.verification.scope }}</dd>
        </dl>
        <details>
          <summary>查看检查明细（{{ data.verification.checks.length }} 项）</summary>
          <p v-for="check in data.verification.checks" :key="check.name">
            {{ check.name }} · {{ check.exit_code === 0 ? '通过' : '未通过' }}
          </p>
        </details>
      </div>
    </section>
    <section class="panel">
      <div class="panel-head">
        <h3>通信协议</h3>
        <span class="badge">{{ data.protocol.version }}</span>
      </div>
      <dl class="panel-body detail-list">
        <dt>密钥协商</dt>
        <dd>{{ data.protocol.handshake }}</dd>
        <dt>消息保护</dt>
        <dd>{{ data.protocol.envelope }}</dd>
        <dt>历史上传</dt>
        <dd>{{ data.protocol.legacy_upload_enabled ? '已开启' : '关闭' }}</dd>
        <dt>观察时间</dt>
        <dd>{{ serverTime(data.observed_at) }}</dd>
      </dl>
    </section>
    <section class="panel">
      <div class="panel-head"><h3>从身份到执行</h3></div>
      <div class="panel-body stack">
        <article v-for="item in data.controls" :key="item.name">
          <h3>{{ item.name }}</h3>
          <p class="subtext">{{ item.detail }}</p>
        </article>
      </div>
    </section>
    <section class="panel">
      <div class="panel-head"><h3>当前数据库记录</h3></div>
      <div class="panel-body">
        <p>
          会话 {{ data.storage.sessions }} · 防重放凭据 {{ data.storage.receipts }} · 命令
          {{ data.storage.commands }}
          <template v-if="data.operations">· 快照 {{ data.operations.media_assets }}</template>
        </p>
      </div>
    </section>
    <section v-if="data.limitations.length" class="panel">
      <div class="panel-head"><h3>验证范围与限制</h3></div>
      <div class="panel-body stack">
        <p v-for="item in data.limitations" :key="item">{{ item }}</p>
      </div>
    </section>
  </div>
  <p v-else-if="loading" role="status">正在读取安全事实…</p>
</template>
