<script setup lang="ts">
defineProps<{ workspace: boolean }>()
</script>

<template>
  <div
    class="home-backdrop"
    :class="{ 'home-backdrop--workspace': workspace }"
    aria-hidden="true"
  />
</template>

<style>
:root {
  --entryway: url('../styles/entryway.webp');
  --room-shade: transparent;
}
.home-backdrop {
  position: fixed;
  inset: 0;
  z-index: -2;
  pointer-events: none;
  overflow: hidden;
}
.home-backdrop::before {
  content: '';
  position: absolute;
  inset: 0;
  background: var(--entryway) center / cover no-repeat var(--room-shade);
  background-blend-mode: multiply;
}
.home-backdrop--workspace::before {
  background-image: url('../styles/living-room.webp');
  inset: -16px;
  filter: blur(7px);
}
:root[data-scheme='dark'] {
  --room-shade: #716553;
}
@media (orientation: portrait) {
  .home-backdrop--workspace::before {
    background-position-x: 16%;
  }
}
/* WebKit/Gecko fallback. Match the local artwork's cover crop, while
   the blurred backdrop continues to handle dynamic content underneath. */
[data-room][style*='--room-lens'] {
  background: rgb(var(--glass-rgb));
}
[data-room][style*='--room-lens']::before {
  --room-width: max(100vw, 100dvh * 940 / 1672);
  --room-height: max(100dvh, 100vw * 1672 / 940);
  content: '';
  pointer-events: none;
  position: absolute;
  z-index: -1;
  inset: 0;
  clip-path: inset(0 round 39px);
  background-color: var(--room-shade);
  background-image: var(--entryway);
  background-blend-mode: multiply;
  background-repeat: no-repeat;
  background-size: var(--room-width) var(--room-height);
  background-position: calc((100vw - var(--room-width)) * 0.5 - var(--room-left))
    calc((100dvh - var(--room-height)) * 0.5 - var(--room-top));
  filter: var(--room-lens) blur(0.55px);
  opacity: calc(1 - var(--material-opacity));
}
:root[data-material='opaque'] .home-backdrop,
:root[data-material='opaque'] [data-room]::before {
  display: none;
}
@media (prefers-reduced-transparency: reduce), (prefers-contrast: more), (forced-colors: active) {
  .home-backdrop,
  [data-room]::before {
    display: none;
  }
}
</style>
