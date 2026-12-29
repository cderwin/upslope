<script setup lang="ts">
import { computed } from 'vue'
import { formatHeight } from '@/pointForecast/units'
import { settings } from '@/settings/settings'
import { agoSeconds, STALE_SECONDS } from '../api'
import { compass, DAY_HOURS, firstSensor, formatValue, HEADLINES, readHeadline, variableUnit } from '../display'
import { MARKER_TOKENS, type MarkerKind } from '../layer'
import type { Network, StationLatest, Station } from '../types'

/**
 * The tile the map shows over a station's dot: its name, where it is and when it last reported, and its last 24
 * hours' headline values (those it measures), as the stations overview has them.
 */
const props = defineProps<{
  station: Station
  /** Its summary, or null before it's loaded (or when it has none). */
  summary: StationLatest | null
  /** When the summaries were worked out (Unix seconds), for whether it's stale. */
  generatedAt: number | null
  networks: Network[]
  /** Its dot's kind, for the swatch. */
  kind: MarkerKind
}>()

const system = computed(() => settings.units)

const networkName = computed(() => {
  const s = props.station
  if (s.kind === 'view') return 'Site'
  return props.networks.find((network) => network.id === s.network)?.name ?? s.network ?? ''
})

const lastObs = computed(() => props.summary?.last_obs ?? props.station.last_obs)
const stale = computed(
  () => lastObs.value === null || (props.generatedAt ?? Date.now() / 1000) - lastObs.value > STALE_SECONDS,
)

const cells = computed(() => {
  const values = props.summary?.summary ?? {}
  return HEADLINES.flatMap((headline) => {
    const { sensor, value, partial } = readHeadline(props.station, values, headline)
    if (!sensor || value === null) return []
    const unit = variableUnit(sensor.variable, sensor.units, system.value)
    let text = `${formatValue(value, unit, headline.signed)} ${unit.label}`
    if (headline.key === 'gust') {
      const direction = firstSensor(props.station, 'wind_direction')
      const now = direction ? values[direction.id]?.latest : undefined
      if (now !== undefined) text += ` ${compass(now)}`
    }
    return [{ key: headline.key, label: headline.label, title: headline.title, text, partial }]
  })
})
</script>

<template>
  <div class="card shadow small station-tile" :class="{ stale }">
    <div class="card-body p-2">
      <div class="d-flex align-items-center gap-2 fw-semibold">
        <span class="swatch" :style="{ '--swatch': `var(${MARKER_TOKENS[kind]})` }" aria-hidden="true"></span>
        <span class="text-truncate">{{ station.name }}</span>
      </div>
      <div class="meta text-body-secondary tnum">
        {{ networkName }}<template v-if="station.elevation_m !== null"> · {{ formatHeight(station.elevation_m, system) }}</template>
        ·
        <span :class="{ 'text-warning-emphasis': stale }">{{ agoSeconds(lastObs) }}</span>
      </div>
      <div v-if="cells.length" class="cells mt-2">
        <div v-for="cell in cells" :key="cell.key" class="cell" :title="cell.title">
          <div class="value tnum">
            {{ cell.text }}<span v-if="cell.partial !== undefined" class="text-body-secondary">*</span>
          </div>
          <div class="label text-body-secondary">{{ cell.label }}</div>
        </div>
      </div>
      <div v-else class="text-body-secondary mt-1">No reports in the last {{ DAY_HOURS }} hours</div>
    </div>
  </div>
</template>

<style scoped>
.station-tile {
  width: max-content;
  min-width: 180px;
  max-width: 260px;
}

.swatch {
  flex-shrink: 0;
  width: 0.625rem;
  height: 0.625rem;
  border-radius: 50%;
  background: var(--swatch);
}

/* a stale station's dot is hollow on the map: so is its swatch */
.stale .swatch {
  background: transparent;
  box-shadow: inset 0 0 0 2px var(--swatch);
}

.meta {
  font-size: 11px;
}

.cells {
  display: grid;
  grid-template-columns: repeat(3, auto);
  gap: 0.25rem 0.75rem;
}

.value {
  font-weight: 500;
  white-space: nowrap;
}

.label {
  font-size: 11px;
  line-height: 1.1;
}
</style>
