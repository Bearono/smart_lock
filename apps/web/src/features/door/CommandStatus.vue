<template>
  <section
    class="command-status"
    :class="`command-status--${status}`"
    role="status"
    aria-live="polite"
  >
    <div v-if="status === 'pending'" class="loading-line" />
    <div class="command-result">
      <p>
        {{
          status === 'executed' && executionMode === 'SIMULATED'
            ? '模拟门锁已确认本次命令执行'
            : labels[status]
        }}
      </p>
      <span v-if="executionMode === 'SIMULATED' && status !== 'executed'">模拟门锁</span>
      <span v-if="detail">{{ detail }}</span>
      <small class="mono">命令 ID：{{ commandId }}</small>
      <button
        v-if="['unknown', 'expired', 'superseded', 'revoked'].includes(status) && !detail"
        class="button button--small"
        type="button"
        @click="start"
      >
        查询原命令结果
      </button>
    </div>
  </section>
</template>

<script>
import { lock } from '../../shared/api/index.ts'
import { retryDelay, matchesDevice } from './doorFlow.js'
import { commandLabels, normalizeCommandStatus, commandDetail } from './commandStatus.js'

export default {
  name: 'CommandStatus',
  props: {
    commandId: { type: String, required: true },
    credential: { type: Object, default: null }
  },
  emits: ['settled'],
  data: () => ({
    status: 'pending',
    detail: '',
    executionMode: 'UNKNOWN',
    labels: commandLabels,
    timer: null,
    controller: null,
    generation: 0
  }),
  watch: { commandId: 'start' },
  mounted() {
    this.start()
  },
  beforeUnmount() {
    this.controller?.abort()
    this.generation++
    clearTimeout(this.timer)
  },
  methods: {
    start() {
      clearTimeout(this.timer)
      this.controller?.abort()
      const controller = new AbortController()
      this.controller = controller
      const generation = ++this.generation
      const deadline = Date.now() + 45000
      this.status = 'pending'
      this.detail = ''
      this.executionMode = 'UNKNOWN'
      const poll = async () => {
        if (controller.signal.aborted || generation !== this.generation) return
        if (Date.now() >= deadline) {
          this.status = 'unknown'
          this.$emit('settled', 'unknown')
          return
        }
        let delay = 1500
        let status = 'unknown'
        let detail = ''
        let executionMode = 'UNKNOWN'
        try {
          const response = this.credential
            ? await lock.getTokenCommand(
                this.credential.unlock_token,
                this.credential.device_id,
                controller.signal
              )
            : await lock.getCommand(this.commandId, controller.signal)
          if (
            response.data?.id === this.commandId &&
            (!this.credential || matchesDevice(response.data, this.credential))
          ) {
            status = normalizeCommandStatus(response.data)
            detail = commandDetail(response.data)
            executionMode = response.data.execution_mode || 'UNKNOWN'
          }
        } catch (failure) {
          if (failure.response?.status === 429)
            delay = Math.max(delay, retryDelay(failure.response, Date.now()))
        }
        if (generation !== this.generation) return
        if (status === 'pending' || status === 'unknown') {
          const remaining = deadline - Date.now()
          if (remaining > 0) {
            this.timer = setTimeout(poll, Math.min(delay, remaining))
            return
          }
          status = 'unknown'
        }
        this.status = status
        this.detail = detail
        this.executionMode = executionMode
        this.$emit('settled', status)
      }
      poll()
    }
  }
}
</script>

<style scoped>
.command-status {
  margin: 0 0 12px;
  border: 1px solid var(--line);
  border-radius: 18px;
  overflow: hidden;
  background: var(--surface-subtle);
}
.command-result {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}
.command-result p {
  font-weight: 550;
}
.command-status--executed {
  background: var(--success-fill);
  border-color: color-mix(in srgb, var(--success) 22%, transparent);
}
.command-status--executed p {
  color: var(--success);
}
.command-status--failed,
.command-status--revoked {
  background: var(--danger-fill);
  border-color: color-mix(in srgb, var(--danger) 22%, transparent);
}
.command-status--failed p,
.command-status--revoked p {
  color: var(--danger);
}
.command-status--unconfirmed,
.command-status--unknown,
.command-status--expired {
  background: var(--warning-fill);
  border-color: color-mix(in srgb, var(--warning) 22%, transparent);
}
small {
  color: var(--muted);
  overflow-wrap: anywhere;
}
</style>
