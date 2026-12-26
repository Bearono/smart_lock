<script setup lang="ts">
import HomeBackdrop from '../shared/ui/HomeBackdrop.vue'
</script>
<template>
  <HomeBackdrop v-if="$route.matched.length" :workspace="Boolean($route.meta.role)" />
  <router-view />
</template>
