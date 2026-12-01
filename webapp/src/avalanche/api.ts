import type { Feature, FeatureCollection, MultiPolygon, Polygon } from 'geojson'
import { onScopeDispose, ref, shallowRef, watch, type Ref } from 'vue'
import type { VariableGroup } from '@/forecast/selection'
import { fetchCanada } from './canada'
import { fetchUnitedStates } from './unitedStates'
import type { AvalancheZone, ZoneSet } from './zone'

/**
 * Avalanche forecasts for the map's avalanche layer: every US and Canadian forecast zone with its current danger
 * rating on the North American Public Avalanche Danger Scale, fetched straight from the forecasters' public APIs
 * (avalanche.org and avalanche.ca, both of which allow cross-origin requests). Each source turns its API into
 * `AvalancheZone`s, so the map and its popup don't care which country a zone is in.
 */

/** The avalanche layer's id, in map URLs (`/map/avalanche`); no forecast variable has it. */
export const AVALANCHE_LAYER = 'avalanche'

/** Its group on the layer rail, after the forecast variables'. */
export const AVALANCHE_GROUP: VariableGroup = {
  name: 'Avalanche',
  variables: [{ id: AVALANCHE_LAYER, name: 'Avalanche danger', group: 'Avalanche', short: 'Danger', disabled: false }],
}

/** Centers publish once a day, mostly in the early morning; a quarter hour is fresh enough. */
export const REFRESH_MS = 15 * 60_000

/** How the map draws a zone: filled in its level's color, gray for no rating, or not at all (only outlined). */
export type ZoneKind = 'rated' | 'unrated' | 'empty'

export interface ZoneStyle {
  /** Its index in `AvalancheForecast.zones`. */
  zone: number
  /** 1–5, or 0 without a rating. */
  level: number
  kind: ZoneKind
}

export interface AvalancheForecast {
  zones: AvalancheZone[]
  geojson: FeatureCollection<Polygon | MultiPolygon, ZoneStyle>
  fetched: Date
}

/** Expired and out-of-season zones aren't filled: the NAC map's style for zones with no current information. */
function kindOf(zone: AvalancheZone): ZoneKind {
  if (zone.status === 'rated') return 'rated'
  return zone.status === 'no-rating' ? 'unrated' : 'empty'
}

const SOURCES: { name: string; fetch: (signal: AbortSignal, now: Date) => Promise<ZoneSet> }[] = [
  { name: 'US', fetch: fetchUnitedStates },
  { name: 'Canadian', fetch: fetchCanada },
]

/**
 * Fetch every source's zones, rated as of `now`. A source that fails is left out and named in `failed`; the
 * others still show.
 */
export async function fetchAvalancheForecast(
  signal: AbortSignal,
  now = new Date(),
): Promise<{ forecast: AvalancheForecast; failed: string[] }> {
  const results = await Promise.allSettled(SOURCES.map((source) => source.fetch(signal, now)))
  const zones: AvalancheZone[] = []
  const features: Feature<Polygon | MultiPolygon, ZoneStyle>[] = []
  const failed: string[] = []
  results.forEach((result, i) => {
    if (result.status === 'rejected') {
      if (!signal.aborted) console.error('[avalanche]', SOURCES[i].name, result.reason)
      failed.push(SOURCES[i].name)
      return
    }
    result.value.zones.forEach((zone, j) => {
      const style: ZoneStyle = { zone: zones.length, level: zone.level ?? 0, kind: kindOf(zone) }
      features.push({ type: 'Feature', geometry: result.value.geometries[j], properties: style })
      zones.push(zone)
    })
  })
  signal.throwIfAborted()
  return { forecast: { zones, geojson: { type: 'FeatureCollection', features }, fetched: now }, failed }
}

/**
 * The avalanche forecast while `enabled`: fetched when turned on, then every `REFRESH_MS` while the page is visible
 * (a hidden tab catches up when shown again), so ratings expire on time.
 */
export function useAvalancheForecast(enabled: Ref<boolean>) {
  // Shallow: MapLibre posts the GeoJSON to its worker, which can't clone Vue's reactive proxies (it loses their
  // properties), and the geometry needn't be reactive anyway.
  const forecast = shallowRef<AvalancheForecast | null>(null)
  const error = ref('')
  const loading = ref(false)
  let abort: AbortController | null = null
  let timer: ReturnType<typeof setInterval> | undefined

  async function load() {
    abort?.abort()
    const controller = (abort = new AbortController())
    loading.value = true
    try {
      const result = await fetchAvalancheForecast(controller.signal)
      forecast.value = result.forecast
      error.value = result.failed.length ? `${result.failed.join(' and ')} forecasts did not load.` : ''
    } finally {
      if (abort === controller) loading.value = false
    }
  }

  function refreshIfStale() {
    if (!enabled.value || document.visibilityState !== 'visible') return
    const fetched = forecast.value?.fetched.getTime() ?? 0
    if (Date.now() - fetched >= REFRESH_MS || error.value) load().catch(() => {}) // aborted
  }

  function stop() {
    clearInterval(timer)
    timer = undefined
    abort?.abort()
    loading.value = false
  }

  watch(
    enabled,
    (on) => {
      stop()
      if (!on) return
      refreshIfStale()
      timer = setInterval(refreshIfStale, 60_000)
    },
    { immediate: true },
  )
  document.addEventListener('visibilitychange', refreshIfStale)
  onScopeDispose(() => {
    stop()
    document.removeEventListener('visibilitychange', refreshIfStale)
  })

  return { forecast, error, loading }
}
