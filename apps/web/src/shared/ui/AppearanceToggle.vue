<script setup lang="ts">
import { darkMode, toggleScheme } from '../material/appearance'
import AppIcon from './AppIcon.vue'
</script>
<template>
  <button
    type="button"
    class="icon-button appearance-toggle"
    :aria-label="darkMode ? '切换到浅色' : '切换到深色'"
    :title="darkMode ? '切换到浅色' : '切换到深色'"
    @click="toggleScheme"
  >
    <AppIcon :name="darkMode ? 'sun' : 'moon'" :size="20" />
  </button>
</template>
