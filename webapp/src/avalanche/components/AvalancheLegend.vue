<script setup lang="ts">
import { DANGER_LABELS, DANGER_LEVELS, DANGER_TOKENS, NO_RATING_TOKEN } from '@/avalanche/zone'

/**
 * The avalanche layer's legend, in the style of the forecast layers' stepped legends: a swatch per rating, in the
 * map's colors, and where the forecasts come from.
 */
defineProps<{
  loading: boolean
  /** Which forecasts didn't load, or ''. */
  error: string
}>()

const STEPS = [
  { label: 'None', token: NO_RATING_TOKEN, title: 'No rating' },
  ...DANGER_LEVELS.map((level) => ({
    label: DANGER_LABELS[level],
    token: DANGER_TOKENS[level],
    title: `${level} – ${DANGER_LABELS[level]}`,
  })),
]
</script>

<template>
  <div>
    <div class="fw-medium mb-1">Avalanche danger</div>
    <div class="legend-steps" role="img" aria-label="Avalanche danger: none, low, moderate, considerable, high, extreme">
      <div v-for="step in STEPS" :key="step.token" class="legend-step" :title="step.title">
        <div class="legend-swatch" :style="{ background: `var(${step.token})` }"></div>
        <div class="legend-label">{{ step.label }}</div>
      </div>
    </div>
    <div v-if="error" class="text-danger mt-1">{{ error }}</div>
    <div v-else-if="loading" class="text-body-secondary mt-1">Loading avalanche forecasts…</div>
    <div class="attribution text-body-secondary mt-1">
      Forecasts from
      <a href="https://avalanche.org" target="_blank" rel="noopener">avalanche.org</a> and
      <a href="https://avalanche.ca" target="_blank" rel="noopener">Avalanche Canada</a>
    </div>
  </div>
</template>

<style scoped>
/* MapLegend's stepped legend, with every label shown and centred under its swatch: these are names, not values, so
   each step is as wide as its name needs (Considerable more than Low) and they share the rest. */
.legend-steps {
  display: flex;
  gap: 2px;
}

.legend-step {
  flex: 1 1 auto;
  min-width: 0;
}

.legend-swatch {
  height: 10px;
}

.legend-label {
  font-size: 11px;
  line-height: 1.2;
  color: var(--up-muted);
  text-align: center;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding-inline: 1px;
}

.attribution {
  font-size: 11px;
}
</style>
