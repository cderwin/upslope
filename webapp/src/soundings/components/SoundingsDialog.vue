<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useBootstrapModal } from '@/annotation/useBootstrapModal'
import { ago } from '@/forecast/api'
import { fetchLatestSounding, fetchStations, stationLabel, type Sounding, type Station } from '@/soundings/api'
import SkewTChart from '@/soundings/components/SkewTChart.vue'
import StationPicker, { type PickerItem } from '@/components/StationPicker.vue'

/** The latest sounding from a station, over the map (`?soundings=<station>`; a bare `?soundings` for the nearest to
 * Seattle). */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{
  /** The station asked for; '' for the nearest to Seattle. */
  station: string
}>()
const emit = defineEmits<{ selectStation: [id: string] }>()

const element = ref<HTMLElement | null>(null)
useBootstrapModal(element, open, () => (open.value = false))

const stations = ref<Station[]>([])
const stationsError = ref('')
const sounding = ref<Sounding | null>(null)
const loading = ref(false)
const soundingError = ref('')

const requested = computed(() => props.station || null)
/** The station shown: the one asked for, else the nearest to Seattle. */
const stationId = computed(() => requested.value ?? stations.value[0]?.id ?? null)
const station = computed(() => stations.value.find((s) => s.id === stationId.value) ?? null)
const pickerItems = computed<PickerItem[]>(() =>
  stations.value.map((s) => ({
    id: s.id,
    label: stationLabel(s),
    detail: `${Math.round(s.distanceMi).toLocaleString()} mi`,
    search: `${s.name} ${s.region ?? ''} ${s.country}`,
  })),
)
const unknownStation = computed(() => stations.value.length > 0 && requested.value !== null && !station.value)

const selected = computed({
  get: () => stationId.value,
  set: (id) => id && emit('selectStation', id),
})

let stationsRequest: AbortController | null = null
let soundingRequest: AbortController | null = null

// The stations load the first time the dialog opens.
watch(
  open,
  async (isOpen) => {
    if (!isOpen || stations.value.length || stationsRequest) return
    const request = (stationsRequest = new AbortController())
    stationsError.value = ''
    try {
      stations.value = await fetchStations(request.signal)
    } catch (e) {
      if (!request.signal.aborted) stationsError.value = message(e)
    } finally {
      stationsRequest = null
    }
  },
  { immediate: true },
)

watch(
  station,
  async (next, previous) => {
    if (!next || next.id === previous?.id) return
    soundingRequest?.abort()
    const request = (soundingRequest = new AbortController())
    sounding.value = null
    soundingError.value = ''
    loading.value = true
    try {
      sounding.value = await fetchLatestSounding(next.id, request.signal)
    } catch (e) {
      if (!request.signal.aborted) soundingError.value = message(e)
    } finally {
      if (soundingRequest === request) loading.value = false
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  stationsRequest?.abort()
  soundingRequest?.abort()
})

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

const VALID_FORMAT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/Los_Angeles',
  weekday: 'short',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  timeZoneName: 'short',
})

/** e.g. `Sun, Nov 15, 4:00 AM PST (12Z, 3 h ago)`. */
const validLabel = computed(() => {
  if (!sounding.value) return ''
  const valid = new Date(sounding.value.valid)
  const utcHour = String(valid.getUTCHours()).padStart(2, '0')
  return `${VALID_FORMAT.format(valid)} (${utcHour}Z, ${ago(sounding.value.valid)})`
})
</script>

<template>
  <div ref="element" class="modal fade" tabindex="-1" aria-labelledby="soundings-title">
    <div class="modal-dialog modal-lg modal-fullscreen-md-down modal-dialog-scrollable">
      <div class="modal-content">
        <div class="modal-header">
          <h5 id="soundings-title" class="modal-title">Soundings</h5>
          <button type="button" class="btn-close" aria-label="Close" @click="open = false"></button>
        </div>
        <div class="modal-body px-sm-4">
          <div v-if="stationsError" class="alert alert-danger">{{ stationsError }}</div>
          <template v-else>
            <StationPicker v-model="selected" class="mb-3" :stations="pickerItems" :disabled="!stations.length" />

            <div v-if="!stations.length" class="text-body-secondary">Loading stations…</div>
            <div v-else-if="unknownStation" class="alert alert-warning">
              There's no active sounding station <code>{{ requested }}</code>. Pick one above.
            </div>
            <template v-else-if="station">
              <p class="text-body-secondary mb-3">
                <template v-if="sounding">
                  {{ sounding.station }} launch, {{ validLabel }}
                </template>
                <template v-else>{{ stationLabel(station) }}</template>
                <template v-if="station.elevationFt !== null">
                  · elevation {{ station.elevationFt.toLocaleString() }} ft
                </template>
                · {{ Math.round(station.distanceMi).toLocaleString() }} mi from Seattle
              </p>

              <div v-if="soundingError" class="alert alert-danger">{{ soundingError }}</div>
              <div v-else-if="loading" class="text-body-secondary">Loading the latest sounding…</div>
              <div v-else-if="!sounding" class="alert alert-secondary">
                No sounding from {{ station.name }} in the last two days.
              </div>
              <SkewTChart v-else class="sounding-chart" :levels="sounding.levels" />

              <p class="small text-body-secondary mt-3 mb-0">
                Data from the
                <a href="https://mesonet.agron.iastate.edu/archive/raob/" target="_blank" rel="noopener">
                  Iowa Environmental Mesonet</a
                >.
              </p>
            </template>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* The diagram is about as tall as it is wide (the library sizes it from its width), so its width is capped by the
   window's height, less the dialog's header, picker and notes, to fit without scrolling; centred, with room either
   side. */
.sounding-chart {
  width: min(100%, calc(100dvh - 22rem));
  min-width: min(100%, 20rem);
  margin-inline: auto;
}
</style>
