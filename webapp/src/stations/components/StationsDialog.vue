<script setup lang="ts">
import { ArrowLeft, Download } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useBootstrapModal } from '@/annotation/useBootstrapModal'
import StationPicker, { type PickerItem } from '@/components/StationPicker.vue'
import { formatHeight, formatLatLon } from '@/pointForecast/units'
import { settings } from '@/settings/settings'
import {
  agoSeconds,
  distanceMi,
  fetchLatest,
  fetchStations,
  fetchTimeseries,
  fetchVariables,
  STALE_SECONDS,
  timeseriesUrl,
} from '../api'
import { compass, DAY_HOURS, firstSensor, formatValue, partialHours, variableUnit } from '../display'
import type { Latest, Station, Timeseries, Variables } from '../types'
import StationsOverview from './StationsOverview.vue'
import StationTable from './StationTable.vue'

/**
 * Weather station observations over the map: every station's last 24 hours (`?stations`), or one station's (or
 * view's) hourly table (`?stations=<id>`, with `:<variable>` to highlight a variable's columns).
 */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{
  /** `<station>` or `<station>:<variable>`; '' for the overview. */
  selection: string
  /** The map's centre: stations are listed nearest it first. */
  center: { lat: number; lon: number }
}>()
const emit = defineEmits<{ select: [selection: string] }>()

const element = ref<HTMLElement | null>(null)
useBootstrapModal(element, open, () => (open.value = false))

const system = computed(() => settings.units)
const stationId = computed(() => props.selection.split(':')[0] || null)
const highlight = computed(() => props.selection.split(':')[1] || null)

// --- the catalog and every station's summary: loaded on opening, and again every REFRESH_MS while open (the stations
// loop checks every 15 minutes) or on reopening once they're that old

const variables = ref<Variables | null>(null)
const stations = ref<Station[]>([])
const latest = ref<Latest | null>(null)
const loadError = ref('')
let loadRequest: AbortController | null = null

const REFRESH_MS = 5 * 60_000
/** When the catalog and summaries were last loaded (ms), or 0. */
let loadedAt = 0

async function load() {
  loadRequest?.abort()
  const request = (loadRequest = new AbortController())
  loadError.value = ''
  try {
    const [v, s, l] = await Promise.all([
      fetchVariables(request.signal),
      fetchStations(request.signal),
      fetchLatest(24, request.signal),
    ])
    variables.value = v
    stations.value = s
    latest.value = l
    loadedAt = Date.now()
  } catch (e) {
    if (request.signal.aborted) return
    // a failed refresh keeps showing what was loaded; it's tried again at the next one
    if (latest.value) console.warn('could not refresh the weather stations', e)
    else loadError.value = message(e)
  }
}


const station = computed(() => stations.value.find((s) => s.id === stationId.value) ?? null)
const unknownStation = computed(() => stations.value.length > 0 && stationId.value !== null && !station.value)

const pickerItems = computed<PickerItem[]>(() =>
  [...stations.value]
    .map((s) => ({ station: s, distance: distanceMi(props.center, s) }))
    .sort((a, b) => a.distance - b.distance)
    .map(({ station: s, distance }) => ({
      id: s.id,
      label: s.name,
      detail: `${s.kind === 'view' ? 'Site' : networkName(s)} · ${Math.round(distance).toLocaleString()} mi`,
      search: `${s.region ?? ''} ${s.network ?? 'site'} ${s.operator ?? ''}`,
    })),
)
const picked = computed({
  get: () => stationId.value,
  set: (id) => id && emit('select', id),
})

function networkName(s: Station): string {
  return variables.value?.networks.find((n) => n.id === s.network)?.name ?? s.network ?? ''
}

// --- one station's hourly values

const RANGES = [
  { label: '24 h', hours: 24 },
  { label: '3 days', hours: 72 },
  { label: '7 days', hours: 168 },
]
const rangeHours = ref(72)
const series = ref<Timeseries | null>(null)
const seriesLoading = ref(false)
const seriesError = ref('')
const window = ref<{ start: number; end: number } | null>(null)
let seriesRequest: AbortController | null = null

async function loadSeries() {
  const current = station.value
  seriesRequest?.abort()
  if (!current) return
  const request = (seriesRequest = new AbortController())
  const end = Math.floor(Date.now() / 3_600_000) * 3600
  // a day more than shown, so the first rows have a 24-hour change
  const start = end - (rangeHours.value + 24) * 3600
  window.value = { start: end - rangeHours.value * 3600, end }
  seriesLoading.value = true
  seriesError.value = ''
  try {
    const loaded = await fetchTimeseries(current.id, start, end, request.signal)
    if (seriesRequest === request) series.value = loaded
  } catch (e) {
    if (!request.signal.aborted) seriesError.value = message(e)
  } finally {
    if (seriesRequest === request) seriesLoading.value = false
  }
}

// by id: a refresh replaces the station objects, and reloads the series itself
watch([() => station.value?.id, rangeHours], ([next], [previous]) => {
  if (next !== previous) series.value = null
  void loadSeries()
})

/** Load everything shown again: the summaries and, on a station, its hours. */
function refresh() {
  void load()
  void loadSeries()
}

let timer: ReturnType<typeof setInterval> | null = null
watch(
  open,
  (isOpen) => {
    if (timer !== null) clearInterval(timer)
    timer = null
    if (!isOpen) return
    if (Date.now() - loadedAt >= REFRESH_MS) refresh()
    timer = setInterval(refresh, REFRESH_MS)
  },
  { immediate: true },
)

const csvUrl = computed(() =>
  station.value && window.value ? timeseriesUrl(station.value.id, window.value.start, window.value.end, 'csv') : null,
)

// --- the station's headline values (its last 24 hours)

const summary = computed(() => latest.value?.stations.find((s) => s.id === station.value?.id) ?? null)

interface Chip {
  label: string
  value: string
  variable: string
  /** Why the value is incomplete, if it is. */
  note?: string
}

const chips = computed<Chip[]>(() => {
  const s = station.value
  if (!s) return []
  const values = summary.value?.summary ?? {}
  const read = (variable: string) => {
    const sensor = firstSensor(s, variable)
    if (!sensor) return null
    return { stats: values[sensor.id] ?? {}, unit: variableUnit(variable, sensor.units, system.value) }
  }
  const out: Chip[] = []
  const add = (variable: string, label: string, value: string | null) => value !== null && out.push({ label, value, variable })
  const shown = (value: number | undefined, found: ReturnType<typeof read>, signed = false) =>
    value === undefined || !found ? null : `${formatValue(value, found.unit, signed)} ${found.unit.label}`

  const temp = read('air_temperature')
  add('air_temperature', 'Now', shown(temp?.stats.latest, temp))
  if (temp && temp.stats.min !== undefined && temp.stats.max !== undefined) {
    add('air_temperature', '24 h low / high', `${formatValue(temp.stats.min, temp.unit)} / ${shown(temp.stats.max, temp)}`)
  }
  const precip = read('precipitation')
  add('precipitation', '24 h precip', shown(precip?.stats.total, precip))
  const precipHours = partialHours(precip?.stats)
  if (precipHours !== undefined && out.at(-1)?.variable === 'precipitation') {
    out[out.length - 1].note = `Only ${precipHours} of the ${DAY_HOURS} hours reported`
  }
  const depth = read('snow_depth')
  add('snow_depth', 'Snow depth', shown(depth?.stats.latest, depth))
  add('snow_depth', '24 h Δ snow', shown(depth?.stats.change, depth, true))
  const fresh = read('new_snow_24h')
  add('new_snow_24h', '24 h new snow', shown(fresh?.stats.latest, fresh))
  const swe = read('snow_water_equivalent')
  add('snow_water_equivalent', '24 h Δ SWE', shown(swe?.stats.change, swe, true))
  const gust = read('wind_gust')
  const direction = read('wind_direction')
  const peak = shown(gust?.stats.max, gust)
  add('wind_gust', 'Peak gust', peak && direction?.stats.latest !== undefined ? `${peak} · now ${compass(direction.stats.latest)}` : peak)
  return out
})

const stale = computed(() => {
  const last = summary.value?.last_obs ?? station.value?.last_obs ?? null
  return last === null || Date.now() / 1000 - last > STALE_SECONDS
})

const attribution = computed(() => {
  if (series.value?.attribution.length) return series.value.attribution
  const s = station.value
  if (!s || !variables.value) return []
  const networks = s.kind === 'view' ? [...new Set(s.stations.map((id) => id.split('-')[0]))] : [s.network]
  return variables.value.networks.filter((n) => networks.includes(n.id)).map((n) => n.attribution)
})

function openStation(id: string, variable: string | null) {
  emit('select', variable ? `${id}:${variable}` : id)
}

onBeforeUnmount(() => {
  if (timer !== null) clearInterval(timer)
  loadRequest?.abort()
  seriesRequest?.abort()
})

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}
</script>

<template>
  <div ref="element" class="modal fade" tabindex="-1" aria-labelledby="stations-title">
    <div class="modal-dialog modal-xl modal-fullscreen-lg-down modal-dialog-scrollable stations-dialog">
      <div class="modal-content">
        <div class="modal-header align-items-start">
          <div class="me-3 min-w-0">
            <h5 id="stations-title" class="modal-title d-flex align-items-center gap-2">
              <button
                v-if="stationId"
                type="button"
                class="btn btn-link btn-sm p-0 text-body-secondary"
                title="All stations"
                @click="emit('select', '')"
              >
                <ArrowLeft :size="20" aria-hidden="true" />
                <span class="visually-hidden">All stations</span>
              </button>
              {{ station ? station.name : 'Weather stations' }}
            </h5>
            <div v-if="station" class="meta text-body-secondary tnum">
              {{ station.kind === 'view' ? 'Site' : networkName(station) }}
              <template v-if="station.elevation_m !== null"> · {{ formatHeight(station.elevation_m, system) }}</template>
              · {{ formatLatLon(station.lat, station.lon) }}
              <span :class="{ 'text-warning': stale }">· reported {{ agoSeconds(summary?.last_obs ?? station.last_obs) }}</span>
            </div>
          </div>
          <StationPicker
            v-model="picked"
            class="picker ms-auto"
            :stations="pickerItems"
            :disabled="!stations.length"
          />
          <button type="button" class="btn-close ms-3" aria-label="Close" @click="open = false"></button>
        </div>
        <div class="modal-body vstack gap-3">
          <div v-if="loadError" class="alert alert-danger py-2 mb-0 small d-flex align-items-center gap-2">
            {{ loadError }}
            <button type="button" class="btn btn-outline-danger btn-sm ms-auto" @click="load">Try again</button>
          </div>
          <div v-else-if="!latest || !variables" class="d-flex align-items-center gap-2 text-body-secondary">
            <span class="spinner-border spinner-border-sm" aria-hidden="true"></span>
            Loading stations…
          </div>

          <template v-else-if="!stationId">
            <StationsOverview
              :stations="stations"
              :latest="latest"
              :networks="variables.networks"
              :center="center"
              @open="openStation"
            />
          </template>

          <div v-else-if="unknownStation" class="alert alert-warning mb-0">
            There's no station <code>{{ stationId }}</code>. Pick one above.
          </div>

          <template v-else-if="station">
            <div v-if="chips.length" class="d-flex flex-wrap gap-2">
              <div
                v-for="chip in chips"
                :key="chip.label"
                class="chip"
                :class="{ active: highlight === chip.variable }"
              >
                <div class="overline">{{ chip.label }}</div>
                <div class="chip-value tnum" :title="chip.note">
                  {{ chip.value }}<span v-if="chip.note" class="partial">*</span>
                </div>
              </div>
            </div>

            <div class="d-flex flex-wrap align-items-center gap-2">
              <div class="btn-group btn-group-sm" role="group" aria-label="Time range">
                <button
                  v-for="option in RANGES"
                  :key="option.hours"
                  type="button"
                  class="btn btn-outline-secondary"
                  :class="{ active: rangeHours === option.hours }"
                  :aria-pressed="rangeHours === option.hours"
                  @click="rangeHours = option.hours"
                >
                  {{ option.label }}
                </button>
              </div>
              <span v-if="seriesLoading" class="spinner-border spinner-border-sm text-body-secondary" aria-hidden="true"></span>
              <a
                v-if="csvUrl"
                class="btn btn-sm btn-outline-secondary ms-auto d-inline-flex align-items-center gap-1"
                :href="csvUrl"
                download
              >
                <Download :size="14" aria-hidden="true" />
                CSV
              </a>
            </div>

            <div v-if="seriesError" class="alert alert-danger py-2 mb-0 small d-flex align-items-center gap-2">
              {{ seriesError }}
              <button type="button" class="btn btn-outline-danger btn-sm ms-auto" @click="loadSeries">Try again</button>
            </div>
            <StationTable
              v-else-if="series && window"
              :class="{ 'opacity-50': seriesLoading }"
              :station="station"
              :series="series"
              :variables="variables.variables"
              :highlight="highlight"
              :since="window.start"
            />
          </template>

          <p v-if="variables" class="small text-body-secondary mb-0">
            <template v-if="attribution.length">Data: {{ attribution.join('; ') }}.</template>
            <template v-else>
              Data:
              <template v-for="(network, i) in variables.networks" :key="network.id">
                <a v-if="network.url" :href="network.url" target="_blank" rel="noopener">{{ network.attribution }}</a>
                <template v-else>{{ network.attribution }}</template>
                <template v-if="i < variables.networks.length - 1">; </template>
              </template>.
            </template>
            Units follow Settings.
          </p>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.picker {
  width: 18rem;
  max-width: 45vw;
}

.min-w-0 {
  min-width: 0;
}

.meta {
  font-size: 13px;
}

.chip {
  padding: 0.35rem 0.7rem;
  border: 1px solid var(--up-line);
  border-radius: var(--bs-border-radius);
  background: var(--up-raised);
}

.chip.active {
  border-color: var(--up-accent);
}

.partial {
  margin-left: 1px;
  color: var(--up-warning);
}

.chip-value {
  font-size: 15px;
  font-weight: 500;
}

@media (min-width: 1200px) {
  .stations-dialog {
    --bs-modal-width: 1240px;
  }
}
</style>
