<script setup lang="ts">
import { MARKER_LABELS, MARKER_TOKENS } from '../layer'

/** The stations overlay's legend: a dot per network, and a hollow one for stations that have stopped reporting. */
defineProps<{
  loading: boolean
  /** Why the stations didn't load, or ''. */
  error: string
}>()
</script>

<template>
  <div>
    <div class="d-flex flex-wrap align-items-center column-gap-3 row-gap-1">
      <span class="fw-medium">Weather stations</span>
      <span v-for="marker in MARKER_LABELS" :key="marker.kind" class="d-inline-flex align-items-center gap-1">
        <span class="dot" :style="{ '--swatch': `var(${MARKER_TOKENS[marker.kind]})` }" aria-hidden="true"></span>
        {{ marker.label }}
      </span>
      <span class="d-inline-flex align-items-center gap-1 text-body-secondary" title="No report in the last 3 hours">
        <span class="dot hollow" :style="{ '--swatch': 'var(--up-muted)' }" aria-hidden="true"></span>
        Stale
      </span>
    </div>
    <div v-if="error" class="text-danger mt-1">{{ error }}</div>
    <div v-else-if="loading" class="text-body-secondary mt-1">Loading weather stations…</div>
  </div>
</template>

<style scoped>
.dot {
  width: 0.625rem;
  height: 0.625rem;
  border-radius: 50%;
  background: var(--swatch);
}

.dot.hollow {
  background: transparent;
  box-shadow: inset 0 0 0 2px var(--swatch);
}
</style>
