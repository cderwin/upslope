<script setup lang="ts">
import { ArrowDown, ArrowUp } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { formatHeight } from '@/pointForecast/units'
import { settings } from '@/settings/settings'
import { agoSeconds, distanceMi, STALE_SECONDS } from '../api'
import { compass, DAY_HOURS, firstSensor, formatValue, partialHours, variableUnit } from '../display'
import type { Latest, Network, SensorSummary, Station } from '../types'

/**
 * Every station's last 24 hours at a glance: one sortable row each, nearest the map's centre first. A value opens
 * that station's table with its column highlighted.
 */
const props = defineProps<{
  stations: Station[]
  latest: Latest
  networks: Network[]
  center: { lat: number; lon: number }
}>()
const emit = defineEmits<{ open: [station: string, variable: string | null] }>()

const system = computed(() => settings.units)

/** A headline: which variable it reads, and what of its summary. */
interface Headline {
  key: string
  label: string
  title: string
  variable: string
  read: (summary: SensorSummary) => number | undefined
  /** A change, shown signed. */
  signed?: boolean
  /** A total, marked when hours are missing. */
  sum?: boolean
}

const HEADLINES: Headline[] = [
  { key: 'temp', label: 'Temp', title: 'Latest air temperature', variable: 'air_temperature', read: (s) => s.latest },
  { key: 'low', label: 'Low', title: '24-hour low', variable: 'air_temperature', read: (s) => s.min },
  { key: 'high', label: 'High', title: '24-hour high', variable: 'air_temperature', read: (s) => s.max },
  { key: 'precip', label: 'Precip', title: '24-hour precipitation', variable: 'precipitation', read: (s) => s.total, sum: true },
  { key: 'depth', label: 'Snow Δ', title: 'Snow depth change over 24 hours', variable: 'snow_depth', read: (s) => s.change, signed: true },
  { key: 'new', label: 'New snow', title: "24-hour snowfall, as the station reports it (NWAC's)", variable: 'new_snow_24h', read: (s) => s.latest },
  { key: 'swe', label: 'SWE Δ', title: 'Snow water equivalent change over 24 hours', variable: 'snow_water_equivalent', read: (s) => s.change, signed: true },
  { key: 'gust', label: 'Gust', title: '24-hour peak gust', variable: 'wind_gust', read: (s) => s.max },
]

interface Row {
  station: Station
  distance: number
  values: Record<string, number | null>
  /** Headline -> how many hours its partial total has. */
  partial: Record<string, number>
  /** Wind direction now, beside the gust. */
  direction: number | null
  lastObs: number | null
  stale: boolean
}

const summaries = computed(() => new Map(props.latest.stations.map((s) => [s.id, s])))

const rows = computed<Row[]>(() =>
  props.stations.map((station) => {
    const summary = summaries.value.get(station.id)?.summary ?? {}
    const values: Record<string, number | null> = {}
    const partial: Record<string, number> = {}
    for (const headline of HEADLINES) {
      const sensor = firstSensor(station, headline.variable)
      values[headline.key] = sensor ? (headline.read(summary[sensor.id] ?? {}) ?? null) : null
      const hours = sensor && headline.sum ? partialHours(summary[sensor.id]) : undefined
      if (hours !== undefined) partial[headline.key] = hours
    }
    const direction = firstSensor(station, 'wind_direction')
    const lastObs = summaries.value.get(station.id)?.last_obs ?? station.last_obs
    return {
      station,
      distance: distanceMi(props.center, station),
      values,
      partial,
      direction: direction ? (summary[direction.id]?.latest ?? null) : null,
      lastObs,
      stale: lastObs === null || props.latest.generated_at - lastObs > STALE_SECONDS,
    }
  }),
)

// --- filters

/** Views ("sites": NWAC's study plots with their ridge-top winds) and each network. */
const groups = computed(() => [
  { id: 'view', name: 'Sites' },
  ...props.networks.map((network) => ({ id: network.id, name: network.name })),
])
const shownGroups = ref<Set<string>>(new Set(['view', ...props.networks.map((network) => network.id)]))
const query = ref('')

function toggle(group: string) {
  const next = new Set(shownGroups.value)
  if (next.has(group)) next.delete(group)
  else next.add(group)
  shownGroups.value = next
}

const filtered = computed(() => {
  const words = query.value.toLowerCase().split(/\s+/).filter(Boolean)
  return rows.value.filter(({ station }) => {
    if (!shownGroups.value.has(station.kind === 'view' ? 'view' : (station.network ?? ''))) return false
    const text = `${station.id} ${station.name} ${station.region ?? ''} ${station.operator ?? ''}`.toLowerCase()
    return words.every((word) => text.includes(word))
  })
})

// --- sorting

type SortKey = 'name' | 'distance' | 'elevation' | 'report' | string
const sortKey = ref<SortKey>('distance')
const descending = ref(false)

function sortBy(key: SortKey) {
  if (sortKey.value === key) descending.value = !descending.value
  else {
    sortKey.value = key
    // the biggest values (most snow, strongest gust) are the interesting ones
    descending.value = !['name', 'distance'].includes(key)
  }
}

function sortValue(row: Row): number | string | null {
  switch (sortKey.value) {
    case 'name':
      return row.station.name.toLowerCase()
    case 'distance':
      return row.distance
    case 'elevation':
      return row.station.elevation_m
    case 'report':
      return row.lastObs
    default:
      return row.values[sortKey.value] ?? null
  }
}

const sorted = computed(() => {
  const sign = descending.value ? -1 : 1
  return [...filtered.value].sort((a, b) => {
    const x = sortValue(a)
    const y = sortValue(b)
    if (x === null && y === null) return a.distance - b.distance
    if (x === null) return 1 // stations without the value go last, whichever way
    if (y === null) return -1
    if (x < y) return -sign
    if (x > y) return sign
    return a.distance - b.distance
  })
})

/** Rows shown: the first PAGE, more on request (some networks have hundreds of stations). */
const PAGE = 100
const limit = ref(PAGE)
watch([query, shownGroups, sortKey, descending], () => (limit.value = PAGE))
const visible = computed(() => sorted.value.slice(0, limit.value))

// --- display

function headlineUnit(headline: Headline): string {
  const variable = headline.variable
  const units = props.stations.flatMap((s) => s.sensors).find((s) => s.variable === variable)?.units ?? ''
  return variableUnit(variable, units, system.value).label
}

function show(row: Row, headline: Headline): string {
  const sensor = firstSensor(row.station, headline.variable)
  if (!sensor) return ''
  return formatValue(row.values[headline.key], variableUnit(sensor.variable, sensor.units, system.value), headline.signed)
}

function networkName(station: Station): string {
  if (station.kind === 'view') return 'Site'
  return props.networks.find((network) => network.id === station.network)?.name ?? station.network ?? ''
}

function ariaSort(key: SortKey): 'ascending' | 'descending' | 'none' {
  if (sortKey.value !== key) return 'none'
  return descending.value ? 'descending' : 'ascending'
}
</script>

<template>
  <div class="vstack gap-2">
    <div class="d-flex flex-wrap align-items-center gap-2">
      <input
        v-model="query"
        class="form-control form-control-sm filter"
        type="search"
        placeholder="Filter stations"
        aria-label="Filter stations"
      />
      <div class="btn-group btn-group-sm" role="group" aria-label="Networks">
        <button
          v-for="group in groups"
          :key="group.id"
          type="button"
          class="btn btn-outline-secondary"
          :class="{ active: shownGroups.has(group.id) }"
          :aria-pressed="shownGroups.has(group.id)"
          @click="toggle(group.id)"
        >
          {{ group.name }}
        </button>
      </div>
      <span class="small text-body-secondary ms-auto tnum">
        {{ filtered.length.toLocaleString() }} stations · last 24 hours
      </span>
    </div>

    <div class="table-responsive overview">
      <table class="table table-sm table-hover align-middle mb-0 small">
        <thead>
          <tr>
            <th scope="col" class="station-col" :aria-sort="ariaSort('name')">
              <button type="button" class="sort" @click="sortBy('name')">
                Station
                <component :is="descending ? ArrowDown : ArrowUp" v-if="sortKey === 'name'" :size="12" aria-hidden="true" />
              </button>
            </th>
            <th scope="col" class="text-end" :aria-sort="ariaSort('distance')">
              <button type="button" class="sort" title="Distance from the map's centre" @click="sortBy('distance')">
                mi
                <component :is="descending ? ArrowDown : ArrowUp" v-if="sortKey === 'distance'" :size="12" aria-hidden="true" />
              </button>
            </th>
            <th
              v-for="headline in HEADLINES"
              :key="headline.key"
              scope="col"
              class="text-end"
              :aria-sort="ariaSort(headline.key)"
            >
              <button type="button" class="sort" :title="headline.title" @click="sortBy(headline.key)">
                {{ headline.label }}
                <span class="unit">{{ headlineUnit(headline) }}</span>
                <component :is="descending ? ArrowDown : ArrowUp" v-if="sortKey === headline.key" :size="12" aria-hidden="true" />
              </button>
            </th>
            <th scope="col" class="text-end" :aria-sort="ariaSort('report')">
              <button type="button" class="sort" @click="sortBy('report')">
                Report
                <component :is="descending ? ArrowDown : ArrowUp" v-if="sortKey === 'report'" :size="12" aria-hidden="true" />
              </button>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in visible" :key="row.station.id" :class="{ 'text-body-secondary': row.stale }">
            <th scope="row" class="station-col">
              <button type="button" class="station-link" @click="emit('open', row.station.id, null)">
                <span class="name">{{ row.station.name }}</span>
                <span class="meta tnum">
                  {{ networkName(row.station) }}<template v-if="row.station.region"> · {{ row.station.region }}</template>
                  <template v-if="row.station.elevation_m !== null">
                    · {{ formatHeight(row.station.elevation_m, system) }}
                  </template>
                </span>
              </button>
            </th>
            <td class="text-end tnum text-body-secondary">{{ Math.round(row.distance).toLocaleString() }}</td>
            <td v-for="headline in HEADLINES" :key="headline.key" class="text-end tnum">
              <button
                v-if="row.values[headline.key] !== null"
                type="button"
                class="value"
                :title="
                  row.partial[headline.key] !== undefined
                    ? `${headline.title}, from only ${row.partial[headline.key]} of the ${DAY_HOURS} hours: open ${row.station.name}`
                    : `${headline.title}: open ${row.station.name}`
                "
                @click="emit('open', row.station.id, headline.variable)"
              >
                {{ show(row, headline)
                }}<span v-if="row.partial[headline.key] !== undefined" class="partial" aria-hidden="true">*</span>
                <span v-if="headline.key === 'gust' && row.direction !== null" class="unit">{{ compass(row.direction) }}</span>
              </button>
              <span v-else-if="firstSensor(row.station, headline.variable)" class="text-body-secondary">—</span>
            </td>
            <td class="text-end tnum text-nowrap" :class="{ 'text-warning': row.stale }">
              {{ agoSeconds(row.lastObs) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="sorted.length > visible.length" class="text-center">
      <button type="button" class="btn btn-sm btn-outline-secondary" @click="limit += PAGE">
        Show {{ Math.min(PAGE, sorted.length - visible.length) }} more of {{ (sorted.length - visible.length).toLocaleString() }}
      </button>
    </div>
    <div v-if="!sorted.length" class="text-body-secondary small">No stations match.</div>
  </div>
</template>

<style scoped>
.filter {
  max-width: 16rem;
}

.overview {
  max-height: 65vh;
  overflow-y: auto;
}

thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--bs-modal-bg);
  white-space: nowrap;
  font-weight: 500;
}

.station-col {
  position: sticky;
  left: 0;
  z-index: 1;
  background: var(--bs-modal-bg);
  min-width: 12rem;
  font-weight: 400;
}

thead .station-col {
  z-index: 3;
}

.sort,
.station-link,
.value {
  border: 0;
  background: none;
  padding: 0;
  color: inherit;
  font: inherit;
}

.sort {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  font-weight: 500;
}

.station-link {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  text-align: start;
}

.station-link .name {
  font-weight: 500;
}

.station-link:hover .name,
.value:hover {
  color: var(--up-link);
  text-decoration: underline;
}

.partial {
  margin-left: 1px;
  color: var(--up-warning);
}

.meta,
.unit {
  font-size: 11px;
  color: var(--up-muted);
}
</style>
