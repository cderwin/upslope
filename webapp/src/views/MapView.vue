<script setup lang="ts">
import { Activity, Info, Menu, Microscope, PenTool, Settings, Thermometer } from '@lucide/vue'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import MapButton from '@/components/MapButton.vue'
import AvalancheLegend from '@/avalanche/components/AvalancheLegend.vue'
import { AVALANCHE_GROUP, AVALANCHE_LAYER, useAvalancheForecast } from '@/avalanche/api'
import ForecastMap from '@/forecast/components/ForecastMap.vue'
import LayerRail from '@/forecast/components/LayerRail.vue'
import MapControls from '@/forecast/components/MapControls.vue'
import MapLegend from '@/forecast/components/MapLegend.vue'
import {
  FORECAST_BASE_URL,
  dataBaseUrl,
  fetchRunManifest,
  fetchStatus,
  runLayers,
  runParam,
  runPathFromParam,
  selectRun,
} from '@/forecast/api'
import {
  modelChoices,
  pickModel,
  resolveSelection,
  sameValidHour,
  variableGroups,
  type Choices,
  type LoadedLayers,
  type Selection,
} from '@/forecast/selection'
import { openRunStatus, setStatus, statusLabel, statusTone } from '@/forecast/status'
import type { ForecastLayer, ForecastStatus, LngLat, RunRef } from '@/forecast/types'
import { usePlayback } from '@/forecast/usePlayback'
import { adminToken } from '@/admin/token'
import { useAnnotationStore } from '@/annotation/store'
import { openSettings, setMapView, setStationsOverlay, settings } from '@/settings/settings'
import PointMenu from '@/pointForecast/components/PointMenu.vue'
import { pointFromParam, pointParam } from '@/pointForecast/point'
import { useQueryDialog } from '@/router/useQueryDialog'
import StationsLegend from '@/stations/components/StationsLegend.vue'
import StationTooltip from '@/stations/components/StationTooltip.vue'
import { stationDots } from '@/stations/layer'
import { useObservations } from '@/stations/observations'
import type { Station } from '@/stations/types'

// Loaded on first use: the dialogs over the map (and the point forecast's charts) aren't needed to show it.
const PointForecastDialog = defineAsyncComponent(() => import('@/pointForecast/components/PointForecastDialog.vue'))
const SoundingsDialog = defineAsyncComponent(() => import('@/soundings/components/SoundingsDialog.vue'))
const StationsDialog = defineAsyncComponent(() => import('@/stations/components/StationsDialog.vue'))
const AboutDialog = defineAsyncComponent(() => import('@/components/AboutDialog.vue'))

/** The layer from the URL (`/map/<layer>`): a variable, or the avalanche layer; the model is `?model=`. */
const props = defineProps<{ layer?: string }>()

const DEFAULT_OPACITY = 0.7

const route = useRoute()
const router = useRouter()
const mapKey = import.meta.env.VITE_MAPTILER_KEY ?? ''

const status = ref<ForecastStatus | null>(null)
/** Map-ready layers of each model's run, for the models whose manifest has loaded. */
const modelLayers = ref<Record<string, ForecastLayer[]>>({})
const error = ref('')

/** `?run=`: a run other than the latest, e.g. `2026-10-29T00Z`. */
const runQuery = computed(() => (typeof route.query.run === 'string' ? route.query.run : undefined))
const runPath = computed(() => (runQuery.value === undefined ? null : runPathFromParam(runQuery.value)))

/** The avalanche layer: avalanche forecast zones, shown instead of a forecast layer, with no model or time. */
const isAvalanche = computed(() => props.layer === AVALANCHE_LAYER)
const queryModel = computed(() => (typeof route.query.model === 'string' ? route.query.model : undefined))
/** The forecast layer last shown, which the map keeps (hidden) on the avalanche layer, so going back is instant. */
const lastForecast = ref<Selection | null>(null)

const choices = computed<Choices | null>(() => {
  if (!status.value) return null
  const loaded: LoadedLayers = {}
  for (const [model, layers] of Object.entries(modelLayers.value)) loaded[model] = new Set(layers.map((l) => l.id))
  return { status: status.value, runPath: runPath.value, loaded, preferred: settings.defaultModel }
})
const selection = computed(() => {
  if (!choices.value) return null
  const requested = isAvalanche.value
    ? { model: lastForecast.value?.model, variable: lastForecast.value?.variable }
    : { model: queryModel.value, variable: props.layer }
  return resolveSelection(choices.value, requested.model, requested.variable)
})
watch(selection, (current) => current && !isAvalanche.value && (lastForecast.value = current))
/** The rail's groups: the forecast variables', then the avalanche layer's. */
const variableOptions = computed(() => (choices.value ? [...variableGroups(choices.value), AVALANCHE_GROUP] : []))
/** The layer the rail shows as selected. */
const railSelected = computed(() => (isAvalanche.value ? AVALANCHE_LAYER : selection.value?.variable ?? ''))
const modelOptions = computed(() =>
  choices.value && selection.value ? modelChoices(choices.value, selection.value.variable) : [],
)

/** The selected layer, once its model's manifest has loaded. */
const selectedLayer = computed(() => {
  const current = selection.value
  return current ? modelLayers.value[current.model]?.find((l) => l.id === current.variable) : undefined
})
/** What the map shows: the selected layer, or the one before it while the selected model's manifest loads. */
const layer = ref<ForecastLayer>()
watch(selectedLayer, (next) => next && (layer.value = next), { immediate: true })

/** Why nothing can be shown, once the status has loaded. */
const noForecast = computed(() => {
  if (!status.value || selection.value) return ''
  if (runPath.value !== null) return `No forecast is available for the ${runQuery.value} run. Runs are kept for two days.`
  return 'No forecast has been drawn yet.'
})
/** Retained runs, when `?run=` names one that isn't available. */
const availableRuns = computed<RunRef[]>(() =>
  noForecast.value && runPath.value !== null
    ? (status.value?.models ?? []).flatMap((model) => model.runs)
    : [],
)
const problem = computed(() => error.value || noForecast.value)

const { index, frames, frame, playing, loaded, seekHour, step } = usePlayback(
  layer,
  computed(() => settings.frameIntervalMs),
)
const hours = computed(() => frames.value.map((f) => f.hour))

function queryNumber(name: string): number | undefined {
  const value = Number(route.query[name])
  return route.query[name] !== undefined && Number.isFinite(value) ? value : undefined
}

const opacity = ref(Math.min(Math.max(queryNumber('opacity') ?? DEFAULT_OPACITY, 0), 1))
/** 3D terrain is a viewer setting (in Settings), not part of the link. */
const terrain = computed(() => settings.terrain)

// On a new layer, show the same valid time as before (the nearest frame), seeded from ?hour= on first load.
// Models' runs start at different times, so keeping the forecast hour would jump in time.
let lastView: { initialized: string; hour: number } | null = null
watch(layer, (next) => {
  if (!next) return
  seekHour((lastView ? sameValidHour(lastView.initialized, lastView.hour, next.initialized) : queryNumber('hour')) ?? 0)
})
// After the watcher above, so it reads the view before the switch.
watch([layer, () => frame.value?.hour], ([current, hour]) => {
  if (current && hour !== undefined) lastView = { initialized: current.initialized, hour }
})

// Mirror the view state into the URL (replace, so playback doesn't flood history), once the selection shows. The
// avalanche layer has no model or hour.
watch([selectedLayer, () => frame.value?.hour, opacity, isAvalanche], ([current, hour, alpha, avalancheShown]) => {
  if (!avalancheShown && (!current || current !== layer.value)) return
  void router.replace({
    name: 'map',
    params: { layer: avalancheShown ? AVALANCHE_LAYER : current!.id },
    // the rest of the query (the open dialogs) stays
    query: {
      ...route.query,
      model: avalancheShown ? undefined : current!.model,
      run: runQuery.value,
      hour: avalancheShown || hour === undefined ? undefined : String(hour),
      opacity: String(alpha),
    },
  })
})

// The avalanche layer's forecasts, fetched while it's shown.
const avalanche = useAvalancheForecast(isAvalanche)
const avalancheShown = computed(() => (isAvalanche.value ? avalanche.forecast.value : null))
const avalancheControls = computed(() =>
  isAvalanche.value ? { updated: avalanche.forecast.value?.fetched ?? null } : null,
)

// Weather stations over the map, whichever layer is shown: a viewer setting, mirrored into the URL (`?obs`) so a link
// shows them too. A link with it turns them on.
if ('obs' in route.query) setStationsOverlay(true)
watch(
  () => settings.stationsOverlay,
  (shown) => {
    if (shown === 'obs' in route.query) return
    void router.replace({ query: { ...route.query, obs: shown ? null : undefined } })
  },
  { immediate: true },
)
const observations = useObservations(computed(() => settings.stationsOverlay))
const dots = computed(() =>
  settings.stationsOverlay && observations.stations.value.length
    ? stationDots(observations.stations.value, observations.latest.value)
    : null,
)
const stationsById = computed(() => new Map(observations.stations.value.map((s) => [s.id, s])))
const summariesById = computed(() => new Map((observations.latest.value?.stations ?? []).map((s) => [s.id, s])))
const forecastMap = ref<InstanceType<typeof ForecastMap>>()

/**
 * From a station's dialog (its coordinates): close it, fly the map to the station and turn the stations on. They're
 * turned on once the dialog has closed, since closing may step back in history, and turning them on rewrites the URL
 * (`?obs`), which would bring the dialog's parameter back.
 */
function showStationOnMap(station: Station) {
  const lngLat: LngLat = [station.lon, station.lat]
  if (forecastMap.value) forecastMap.value.flyTo(lngLat)
  else setMapView({ center: lngLat, zoom: Math.max(settings.mapView?.zoom ?? 0, 11) }) // the map opens there
  if (settings.stationsOverlay) {
    stations.open.value = false
    return
  }
  const stop = watch(stations.value, (selection) => {
    if (selection !== null) return
    stop()
    setStationsOverlay(true)
  })
  stations.open.value = false
}
const dotKinds = computed(() => new Map((dots.value?.features ?? []).map((f) => [f.properties.id, f.properties.kind])))

// Admins can send the current frame to the annotation page.
const annotations = useAnnotationStore()

/** Admins can send a UW WRF frame (a layer with an annotation maptype) to the annotation page. */
const canAnnotate = computed(() => Boolean(adminToken.token && layer.value?.maptype && !isAvalanche.value))
const annotateError = ref('')

async function annotateFrame() {
  const current = layer.value
  const hour = frame.value?.hour
  if (!current || hour === undefined) return
  annotateError.value = ''
  const added = await annotations.promote(current.model, current.id, hour)
  if (added) void router.push({ name: 'annotation-image', params: { maptype: added.maptype, image: added.image } })
  else annotateError.value = annotations.state.error || 'Could not add the frame.'
}

function show(model: string, variable: string) {
  void router.replace({ name: 'map', params: { layer: variable }, query: { ...route.query, model } })
}

/** Switch variable, keeping the model if it has the variable (else the viewer's, or the config's, default). */
function selectVariable(variable: string) {
  if (variable === AVALANCHE_LAYER) {
    void router.replace({ name: 'map', params: { layer: variable }, query: { ...route.query, model: undefined, hour: undefined } })
    return
  }
  const model = choices.value && pickModel(choices.value, variable, selection.value?.model)
  if (model) show(model.id, variable)
}

function selectModel(model: string) {
  if (selection.value) show(model, selection.value.variable)
}

function showLatest() {
  void router.replace({ query: { ...route.query, run: undefined } })
}

let abort = new AbortController()
/** Bumped by each `load`, so manifests fetched for an older status are dropped. */
let generation = 0
const pending = new Map<string, Promise<void>>()

/** Load a model's manifest for the run shown, unless it's loaded; a load already under way is shared. */
function loadModel(id: string, gen: number, signal: AbortSignal): Promise<void> {
  const current = status.value
  const model = current?.models.find((m) => m.id === id)
  const run = model ? selectRun(model, runPath.value) : null
  const key = `${gen}/${id}`
  if (!current || !model || !run || modelLayers.value[id]) return Promise.resolve()
  let loading = pending.get(key)
  if (!loading) {
    const base = dataBaseUrl(current)
    loading = fetchRunManifest(base, id, run, signal)
      .then((manifest) => {
        if (gen === generation) modelLayers.value = { ...modelLayers.value, [id]: runLayers(base, manifest, run, model) }
      })
      .finally(() => pending.delete(key))
    pending.set(key, loading)
  }
  return loading
}

/** Load the selected model's manifest, then the others', so switching models doesn't wait. */
async function loadSelected(id: string) {
  const gen = generation
  const { signal } = abort
  try {
    await loadModel(id, gen, signal)
  } catch (e) {
    if (!signal.aborted && gen === generation) error.value = e instanceof Error ? e.message : String(e)
    return
  }
  for (const model of status.value?.models ?? []) {
    loadModel(model.id, gen, signal).catch(() => {
      // Tried again, with the error shown, if the model is selected.
    })
  }
}

watch(
  () => selection.value?.model,
  (id) => id && void loadSelected(id),
)

/** Load the status, then the selected model's manifest. A refresh keeps showing the map meanwhile. */
async function load() {
  abort.abort()
  abort = new AbortController()
  const { signal } = abort
  const gen = ++generation
  error.value = ''
  try {
    if (runQuery.value !== undefined && runPath.value === null) {
      throw new Error(`"${runQuery.value}" is not a model run; use a time like 2026-10-29T00Z.`)
    }
    const current = await fetchStatus(signal)
    if (gen !== generation) return
    status.value = current
    setStatus(current)
    modelLayers.value = {}
    if (selection.value) await loadSelected(selection.value.model)
  } catch (e) {
    if (!signal.aborted) error.value = e instanceof Error ? e.message : String(e)
  }
}

watch(runQuery, () => void load())

// --- dialogs over the map, each open while the URL has its parameter (so it can be shared, and Back closes it)

/** The point forecast: `?point=lat,lon`. */
const pointDialog = useQueryDialog('point', pointFromParam)
const forecastPoint = pointDialog.value
const forecastOpen = pointDialog.open
/** The point the dialog shows: kept while it animates closed. */
const dialogPoint = ref<LngLat | null>(forecastPoint.value)
watch(forecastPoint, (point) => point && (dialogPoint.value = point))

/** Soundings: `?soundings=<station>`, or a bare `?soundings` for the nearest station to Seattle. */
const soundings = useQueryDialog('soundings', (raw) => raw)
/** The station the dialog shows (kept while it animates closed); null until it's first opened. */
const soundingsStation = ref<string | null>(soundings.value.value)
watch(soundings.value, (station) => station !== null && (soundingsStation.value = station))

/** Weather stations: a bare `?stations` for every station's last 24 hours, `?stations=<id>[:<variable>]` for one. */
const stations = useQueryDialog('stations', (raw) => raw)
/** What the dialog shows (kept while it animates closed); null until it's first opened. */
const stationsSelection = ref<string | null>(stations.value.value)
watch(stations.value, (selection) => selection !== null && (stationsSelection.value = selection))
/** Stations are listed nearest the map's centre (where it was last left), else Snoqualmie Pass. */
const stationsCenter = computed(() => {
  const [lon, lat] = settings.mapView?.center ?? [-121.41, 47.42]
  return { lat, lon }
})

/** About: `?about`. */
const about = useQueryDialog('about', () => true)
/** Mounted once first opened, so it can animate closed. */
const aboutMounted = ref(about.open.value)
watch(about.open, (isOpen) => isOpen && (aboutMounted.value = true))

/** From About's link: Soundings replaces it (Back then goes to the map). */
function aboutToSoundings() {
  void router.replace({ query: { ...route.query, about: undefined, soundings: null } })
}

/** Whether point forecasts cover a point: inside the forecast area (or the area isn't known yet). */
function inDomain([lon, lat]: LngLat): boolean {
  const domain = status.value?.domain
  if (!domain) return true
  const [west, south, east, north] = domain
  return lon >= west && lon <= east && lat >= south && lat <= north
}

function openPointForecast(lngLat: LngLat) {
  pointDialog.show(pointParam(lngLat))
}

/** Opacity changes in tenths; values from older links (e.g. 0.75) land on the nearest tenth. */
function stepOpacity(delta: 1 | -1) {
  opacity.value = Math.min(Math.max(Math.round(opacity.value * 10 + delta) / 10, 0), 1)
}

const rail = ref<InstanceType<typeof LayerRail>>()

function onKeydown(event: KeyboardEvent) {
  const target = event.target as HTMLElement | null
  if (target?.closest('input, select, textarea, button')) return
  if (document.body.classList.contains('modal-open')) return // a dialog covers the map
  // The avalanche layer has no time steps to play through.
  if (isAvalanche.value && [' ', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return
  if (event.key === ' ') playing.value = !playing.value
  else if (event.key === 'ArrowLeft') step(-1)
  else if (event.key === 'ArrowRight') step(1)
  else if (event.key === '[') stepOpacity(-1)
  else if (event.key === ']') stepOpacity(1)
  else if (event.key === 's' && !event.altKey && !event.ctrlKey && !event.metaKey) setStationsOverlay(!settings.stationsOverlay)
  else if (/^[1-9]$/.test(event.key) && !event.altKey && !event.ctrlKey && !event.metaKey) {
    rail.value?.activate(Number(event.key) - 1) // a layer group; again, its next layer
  } else return
  event.preventDefault()
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  void load()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  abort.abort()
})
</script>

<template>
  <div class="map-view">
    <div v-if="!mapKey" class="container py-4">
      <div class="alert alert-warning">
        Set <code>VITE_MAPTILER_KEY</code> in the repo-root <code>.env.local</code> and restart the dev server to use the map.
      </div>
    </div>
    <div v-else-if="problem" class="container py-4">
      <div class="alert alert-danger">
        <p class="mb-1">{{ problem }}</p>
        <div v-if="availableRuns.length || runQuery !== undefined" class="small">
          <template v-if="availableRuns.length">
            Available runs:
            <template v-for="(run, i) in availableRuns" :key="run.path">
              <span v-if="i">, </span>
              <RouterLink :to="{ query: { ...route.query, run: runParam(run) } }">{{ runParam(run) }}</RouterLink>
            </template>
            ·
          </template>
          <a href="#" @click.prevent="showLatest">Show the latest run</a>
        </div>
        <div v-if="status" class="small mt-1">
          <a href="#" @click.prevent="openRunStatus">Model run status</a>
        </div>
        <small v-else>
          Forecast data comes from <code>{{ FORECAST_BASE_URL }}/status</code>. In development, run the local
          stack (<code>just up</code>), which the dev server proxies <code>/fx</code> to.
        </small>
      </div>
    </div>
    <template v-else-if="layer && frame && selection">
      <div v-if="!layer.latest && !isAvalanche" class="run-banner alert alert-warning py-1 px-2 mb-0 small shadow-sm">
        Showing an older model run.
        <a href="#" class="alert-link" @click.prevent="showLatest">Show the latest</a>
      </div>
      <ForecastMap
        ref="forecastMap"
        :map-key="mapKey"
        :layer="isAvalanche ? null : layer"
        :frame-index="index"
        :opacity="opacity"
        :terrain="terrain"
        :pin="forecastPoint"
        :avalanche="avalancheShown"
        :stations="dots"
        @station="(id) => stations.show(id)"
      >
        <template #point-menu="{ lngLat, value, zone, close }">
          <PointMenu
            :lng-lat="lngLat"
            :value="value"
            :zone="zone"
            :available="inDomain(lngLat)"
            @forecast="(at) => (close(), openPointForecast(at))"
          />
        </template>
        <template #station-tooltip="{ id }">
          <StationTooltip
            v-if="stationsById.get(id)"
            :station="stationsById.get(id)!"
            :summary="summariesById.get(id) ?? null"
            :generated-at="observations.latest.value?.generated_at ?? null"
            :networks="observations.variables.value?.networks ?? []"
            :kind="dotKinds.get(id) ?? 'other'"
          />
        </template>
      </ForecastMap>
      <MapLegend v-if="isAvalanche" name="Avalanche danger" :legend="null" :attribution="null">
        <AvalancheLegend :loading="avalanche.loading.value" :error="avalanche.error.value" />
        <StationsLegend
          v-if="settings.stationsOverlay"
          class="stations-legend"
          :loading="observations.loading.value && !dots"
          :error="observations.error.value"
        />
      </MapLegend>
      <MapLegend v-else :name="layer.name" :legend="layer.legend" :attribution="layer.attribution">
        <template v-if="settings.stationsOverlay" #default>
          <StationsLegend :loading="observations.loading.value && !dots" :error="observations.error.value" />
        </template>
      </MapLegend>
      <LayerRail
        ref="rail"
        :groups="variableOptions"
        :selected="railSelected"
        :stations="settings.stationsOverlay"
        @select="selectVariable"
        @stations="setStationsOverlay"
      />
      <MapControls
        v-model:index="index"
        :avalanche="avalancheControls"
        :opacity="opacity"
        v-model:playing="playing"
        :models="modelOptions"
        :selection="selection"
        :layer="layer"
        :hours="hours"
        :loaded="loaded"
        @select-model="selectModel"
        @step="step"
        @step-opacity="stepOpacity"
      >
        <!-- only UW WRF frames (which have a maptype) are georegistered with annotations -->
        <template v-if="canAnnotate" #menu>
          <li>
            <button
              type="button"
              class="dropdown-item"
              :disabled="annotations.state.busy"
              title="Download this frame from the model's latest run and open it on the annotation page"
              @click="annotateFrame"
            >
              Annotate this frame
            </button>
          </li>
        </template>
        <!-- The menu closes on click, so the annotation's progress and errors show in the panel. -->
        <div v-if="annotations.state.busy" class="small text-body-secondary">
          <span class="spinner-border spinner-border-sm me-1"></span>
          Adding the frame for annotation…
        </div>
        <div v-else-if="annotateError" class="small text-danger">{{ annotateError }}</div>
      </MapControls>
    </template>
    <div v-else class="d-flex h-100 align-items-center justify-content-center text-body-secondary">
      Loading forecast…
    </div>
    <!-- The rest of the app, as round buttons along the top-right edge; the menu holds the less used ones -->
    <nav class="map-buttons" aria-label="Upslope">
      <!-- Only admins (a stored token) can use the annotation tool. -->
      <MapButton v-if="adminToken.token" label="Annotation" @click="router.push({ name: 'annotation' })">
        <PenTool aria-hidden="true" />
      </MapButton>
      <MapButton label="Weather stations" @click="stations.show()"><Thermometer aria-hidden="true" /></MapButton>
      <MapButton label="Soundings" @click="soundings.show()"><Microscope aria-hidden="true" /></MapButton>
      <div class="dropdown">
        <MapButton :label="`Menu · ${statusLabel}`" data-bs-toggle="dropdown" data-bs-offset="0,8" aria-expanded="false">
          <Menu aria-hidden="true" />
          <template #badge><span class="status-dot ringed" :class="`bg-${statusTone}`"></span></template>
        </MapButton>
        <ul class="dropdown-menu dropdown-menu-end shadow">
          <li>
            <button type="button" class="dropdown-item d-flex align-items-center gap-2" @click="openSettings">
              <Settings :size="16" aria-hidden="true" />
              Settings
            </button>
          </li>
          <li>
            <button type="button" class="dropdown-item d-flex align-items-center gap-2" @click="about.show()">
              <Info :size="16" aria-hidden="true" />
              About Upslope
            </button>
          </li>
          <li>
            <button
              type="button"
              class="dropdown-item d-flex align-items-center gap-2"
              :title="statusLabel"
              @click="openRunStatus"
            >
              <Activity :size="16" aria-hidden="true" />
              Forecast status
              <span class="status-dot ms-auto" :class="`bg-${statusTone}`" aria-hidden="true"></span>
            </button>
          </li>
        </ul>
      </div>
    </nav>
    <PointForecastDialog v-if="dialogPoint" v-model:open="forecastOpen" :point="dialogPoint" />
    <SoundingsDialog
      v-if="soundingsStation !== null"
      v-model:open="soundings.open.value"
      :station="soundingsStation"
      @select-station="soundings.replace"
    />
    <StationsDialog
      v-if="stationsSelection !== null"
      v-model:open="stations.open.value"
      :selection="stationsSelection"
      :center="stationsCenter"
      @select="stations.replace"
      @show-on-map="showStationOnMap"
    />
    <AboutDialog v-if="aboutMounted" v-model:open="about.open.value" @soundings="aboutToSoundings" />
  </div>
</template>

<style scoped>
.map-view {
  position: absolute;
  inset: 0;
}

.run-banner {
  position: absolute;
  top: 10px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 2;
}

/* On phones the banner sits under the buttons along the top. */
@media (max-width: 575.98px) {
  .run-banner {
    top: 58px;
    left: 10px;
    right: 10px;
    transform: none;
  }
}

.map-buttons {
  position: absolute;
  top: 10px;
  right: 10px;
  z-index: 2;
  display: flex;
  gap: 8px;
}

/* Under the avalanche scale, set apart like MapLegend's extra legends. */
.stations-legend {
  margin-top: 0.5rem;
  padding-top: 0.5rem;
  border-top: var(--bs-border-width) solid var(--bs-border-color-translucent);
}

/* The forecast status: on the menu button (summing it up) and beside its entry in the menu. */
.status-dot {
  display: inline-block;
  width: 0.625rem;
  height: 0.625rem;
  border-radius: 50%;
}

/* ringed, so it reads on the white circle */
.status-dot.ringed {
  box-shadow: 0 0 0 2px var(--up-overlay-label-bg);
}
</style>
