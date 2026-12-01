<script setup lang="ts">
/**
 * A round white button floating over the map, holding a Lucide icon: the ways to the rest of the app, along the top.
 * White in both themes, like the imagery it sits on. The `badge` slot puts a small dot on its corner.
 */
defineProps<{
  label: string
  /** Pressed (a toggle that's on, or the layer rail's group being shown): filled with the accent. */
  active?: boolean
  disabled?: boolean
}>()
defineEmits<{ click: [] }>()
</script>

<template>
  <button
    type="button"
    class="map-button"
    :class="{ active }"
    :title="label"
    :aria-label="label"
    :aria-pressed="active === undefined ? undefined : active"
    :disabled="disabled"
    @click="$emit('click')"
  >
    <slot />
    <span v-if="$slots.badge" class="map-button-badge"><slot name="badge" /></span>
  </button>
</template>

<style scoped>
.map-button {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: var(--map-button-size, 40px);
  height: var(--map-button-size, 40px);
  padding: 0;
  border: none;
  border-radius: 50%;
  background: var(--up-overlay-label-bg);
  color: var(--up-overlay-label-ink);
  box-shadow: 0 2px 8px var(--up-overlay-shadow);
  cursor: pointer;
  transition: transform 0.15s ease;
}

.map-button :deep(.lucide) {
  width: 20px;
  height: 20px;
}

.map-button:hover:not(:disabled) {
  transform: translateY(-1px);
}

.map-button.active {
  background: var(--up-accent);
  color: var(--up-on-accent);
}

.map-button:disabled {
  cursor: default;
  opacity: 0.55;
}

.map-button:focus-visible {
  outline: none;
  box-shadow: 0 0 0 0.25rem var(--bs-focus-ring-color);
}

.map-button-badge {
  position: absolute;
  top: 1px;
  right: 1px;
  display: flex;
}
</style>
