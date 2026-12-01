<script setup lang="ts">
import { DANGER_ICONS, DANGER_LABELS, DANGER_LEVELS, NO_RATING_ICON } from '@/avalanche/api'

/** The danger scale, under the forecast's legend while avalanche zones are shown, with where they come from. */
defineProps<{
  loading: boolean
  /** Why the forecast didn't load, or ''. */
  error: string
}>()
</script>

<template>
  <div class="avalanche-legend">
    <div class="fw-medium mb-1">Avalanche danger</div>
    <div class="levels" role="list">
      <div v-for="level in DANGER_LEVELS" :key="level" class="level" role="listitem">
        <img :src="DANGER_ICONS[level]" alt="" />
        <span :title="`${level} – ${DANGER_LABELS[level]}`">{{ DANGER_LABELS[level] }}</span>
      </div>
      <div class="level" role="listitem">
        <img :src="NO_RATING_ICON" alt="" />
        <span>No rating</span>
      </div>
    </div>
    <div v-if="error" class="text-danger mt-1">{{ error }}</div>
    <div v-else-if="loading" class="text-body-secondary mt-1">Loading avalanche forecasts…</div>
    <div class="attribution text-body-secondary mt-1">
      Forecasts from US avalanche centers via
      <a href="https://avalanche.org" target="_blank" rel="noopener">avalanche.org</a>
    </div>
  </div>
</template>

<style scoped>
.levels {
  display: flex;
  gap: 4px;
}

.level {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  font-size: 10.5px;
  line-height: 1.2;
  color: var(--up-muted);
  text-align: center;
  white-space: nowrap;
}

.level img {
  height: 20px;
  width: auto;
  max-width: 100%;
}

.attribution {
  font-size: 11px;
}
</style>
