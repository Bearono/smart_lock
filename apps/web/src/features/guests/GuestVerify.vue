<script setup lang="ts">
import type { UnlockCredential } from '../door/contracts'
import { reactive, toRefs, onScopeDispose } from 'vue'
import { mfa, lock } from '../../shared/api/index.ts'
import { createGuestFlow } from './guestFlow.js'
import CommandStatus from '../door/CommandStatus.vue'
import AppIcon from '../../shared/ui/AppIcon.vue'
import InlineNotice from '../../shared/ui/InlineNotice.vue'
const state = reactive({
  code: '',
  busy: false,
  error: '',
  credential: null as UnlockCredential | null,
  receipt: null as UnlockCredential | null,
  commandId: '',
  status: 'pending',
  stage: 'idle',
  retryAt: 0,
  uncertain: false,
  disposed: false
})
const { code, busy, error, credential, receipt, commandId, status, stage, uncertain } =
  toRefs(state)
const flow = createGuestFlow(state, {
  verifyGuest: mfa.verifyGuest,
  consumeToken: lock.consumeToken,
  queryOutcome: lock.getTokenCommand
})
onScopeDispose(flow.dispose)
</script>
<template>
  <div class="guest-page">
    <div class="brand">
      <div class="brand-symbol"><AppIcon name="lock" :size="22" /></div>
      <div>
        <div class="brand-name">SmartLock</div>
        <p class="subtext">访客通行</p>
      </div>
    </div>
    <main class="panel guest-card">
      <div class="empty-icon"><AppIcon name="guests" :size="26" /></div>
      <h1>{{ commandId ? '查看执行结果' : '访客通行' }}</h1>
      <div class="steps">
        <div class="step step--active">01 · 验证凭证</div>
        <div class="step" :class="{ 'step--active': !!commandId }">02 · 执行确认</div>
      </div>
      <form v-if="!commandId" class="form-section" @submit.prevent="flow.submit()">
        <div class="field">
          <label for="guest-code">访客凭证</label>
          <input
            id="guest-code"
            v-model="code"
            autocomplete="off"
            spellcheck="false"
            placeholder="粘贴或输入访客凭证"
            required
            :disabled="busy || !!credential || uncertain"
          />
        </div>
        <InlineNotice v-if="error" :tone="uncertain || credential ? 'warning' : 'danger'">
          {{ error }}
        </InlineNotice>
        <div
          v-if="busy"
          class="loading-line"
          role="status"
          :aria-label="stage === 'verify' ? '正在验证凭证' : '正在提交命令'"
        />
        <p v-if="credential" class="subtext mono">目标设备：{{ credential.device_id }}</p>
        <button class="button button--primary" :disabled="busy || !!state.retryAt || !code.trim()">
          {{
            state.retryAt
              ? '请稍候再试'
              : busy
                ? stage === 'verify'
                  ? '正在验证凭证…'
                  : '正在提交命令…'
                : credential || uncertain
                  ? '继续本次通行'
                  : '验证并申请开门'
          }}
        </button>
        <template v-if="(credential || uncertain) && !busy && !state.retryAt">
          <p class="subtext">退出会清除本机查询凭据，已提交的命令仍可能执行。请先核对门锁状态。</p>
          <button class="button" type="button" @click="flow.reset()">结束本次操作并清除凭据</button>
        </template>
        <p class="subtext">验证通过时会使用一次验证额度。请勿反复提交或刷新页面。</p>
      </form>
      <div v-else class="stack">
        <p class="subtext mono">目标设备：{{ receipt?.device_id }}</p>
        <CommandStatus
          :command-id="commandId"
          :credential="receipt || undefined"
          @settled="status = $event"
        />
        <button
          v-if="!['pending', 'unknown'].includes(status)"
          class="button"
          @click="flow.reset()"
        >
          验证其他凭证
        </button>
        <p v-else class="subtext">请先确认当前操作结果。</p>
      </div>
      <div class="auth-links">
        <RouterLink to="/">返回账户登录</RouterLink>
      </div>
    </main>
  </div>
</template>
