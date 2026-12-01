import type { Feature, FeatureCollection, MultiPolygon, Polygon } from 'geojson'
import { onScopeDispose, ref, shallowRef, watch, type Ref } from 'vue'
import considerableIcon from '@/assets/avalanche/3-considerable.svg'
import extremeIcon from '@/assets/avalanche/5-extreme.svg'
import highIcon from '@/assets/avalanche/4-high.svg'
import lowIcon from '@/assets/avalanche/1-low.svg'
import moderateIcon from '@/assets/avalanche/2-moderate.svg'
import noRatingIcon from '@/assets/avalanche/no-rating.svg'

/**
 * Avalanche forecasts from the National Avalanche Center's public API (avalanche.org), which allows cross-origin
 * requests: every US forecast zone as a polygon, with its center's current danger rating. See
 * https://github.com/NationalAvalancheCenter/Avalanche.org-Public-API-Docs.
 */

export const MAP_LAYER_URL = 'https://api.avalanche.org/v2/public/products/map-layer'
/** Centers publish once a day, mostly in the early morning; a quarter hour is fresh enough. */
export const REFRESH_MS = 15 * 60_000
const TIMEOUT_MS = 15_000

/** The North American Public Avalanche Danger Scale. */
export type DangerLevel = 1 | 2 | 3 | 4 | 5

export const DANGER_LEVELS: DangerLevel[] = [1, 2, 3, 4, 5]

export const DANGER_LABELS: Record<DangerLevel, string> = {
  1: 'Low',
  2: 'Moderate',
  3: 'Considerable',
  4: 'High',
  5: 'Extreme',
}

/** The scale's icons (the danger scale repo's web SVGs, in `src/assets/avalanche/`). */
export const DANGER_ICONS: Record<DangerLevel, string> = {
  1: lowIcon,
  2: moderateIcon,
  3: considerableIcon,
  4: highIcon,
  5: extremeIcon,
}
export const NO_RATING_ICON = noRatingIcon

/** A zone's properties as the API sends them (the ones used). */
interface ZoneProperties {
  name: string
  center: string
  center_link: string | null
  center_id: string
  off_season: boolean | null
  travel_advice: string | null
  danger_level: number
  /** Fill and outline, for the web; gray with a blue outline for zones with information but no rating. */
  color: string
  stroke: string
  fillOpacity?: number
  /** The forecast (or summary) on the center's site. */
  link: string | null
  /** Naive ISO times, in UTC. */
  start_date: string | null
  end_date: string | null
  warning: { product: unknown } | null
}

/**
 * Why a zone has its rating: rated, no rating published (summaries only, or early season), a rating that has
 * expired (never shown, per the API's terms), or the center is closed for the season.
 */
export type ZoneStatus = 'rated' | 'no-rating' | 'expired' | 'off-season'

/** One forecast zone, as the map and its popup show it. */
export interface AvalancheZone {
  name: string
  center: string
  centerId: string
  centerUrl: string | null
  /** The zone's forecast on its center's site. */
  url: string | null
  status: ZoneStatus
  /** The danger rating shown; null unless `status` is `rated`. */
  level: DangerLevel | null
  travelAdvice: string | null
  issued: Date | null
  expires: Date | null
  /** An avalanche warning is in effect. */
  warning: boolean
}

/** What the map draws per zone: its index in `zones`, and its colors. */
export interface ZoneStyle {
  zone: number
  fill: string
  stroke: string
  fillOpacity: number
  extreme: boolean
}

export interface AvalancheForecast {
  zones: AvalancheZone[]
  geojson: FeatureCollection<Polygon | MultiPolygon, ZoneStyle>
  fetched: Date
}

/** The API's times carry no zone; they're UTC (BTAC's issue time of 13:13 is 6:13 am Mountain). */
function parseTime(value: string | null): Date | null {
  if (!value) return null
  const time = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`)
  return Number.isNaN(time.getTime()) ? null : time
}

function zoneFrom(p: ZoneProperties, now: Date): AvalancheZone {
  const expires = parseTime(p.end_date)
  const rated = Number.isInteger(p.danger_level) && p.danger_level >= 1 && p.danger_level <= 5
  let status: ZoneStatus = 'no-rating'
  if (p.off_season) status = 'off-season'
  else if (rated && expires && expires <= now) status = 'expired'
  else if (rated) status = 'rated'
  return {
    name: p.name,
    center: p.center,
    centerId: p.center_id,
    centerUrl: p.center_link || null,
    url: p.link || null,
    status,
    level: status === 'rated' ? (p.danger_level as DangerLevel) : null,
    travelAdvice: p.travel_advice || null,
    issued: parseTime(p.start_date),
    expires,
    warning: Boolean(p.warning?.product),
  }
}

/** An expired rating is drawn as the API's "no information" zones are: no fill, just its outline. */
function styleFrom(p: ZoneProperties, zone: AvalancheZone, index: number): ZoneStyle {
  return {
    zone: index,
    fill: p.color,
    stroke: p.stroke,
    fillOpacity: zone.status === 'expired' ? 0 : (p.fillOpacity ?? 0.5),
    extreme: zone.level === 5,
  }
}

/** Fetch every zone's forecast, rated as of `now`. */
export async function fetchAvalancheForecast(signal: AbortSignal, now = new Date()): Promise<AvalancheForecast> {
  const response = await fetch(MAP_LAYER_URL, { signal: AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]) })
  if (!response.ok) throw new Error(`Could not load avalanche forecasts (${response.status} ${response.statusText})`)
  const data = (await response.json()) as FeatureCollection<Polygon | MultiPolygon | null, ZoneProperties>
  const zones: AvalancheZone[] = []
  const features: Feature<Polygon | MultiPolygon, ZoneStyle>[] = []
  for (const feature of data.features) {
    if (!feature.geometry || !feature.properties) continue
    const zone = zoneFrom(feature.properties, now)
    features.push({ type: 'Feature', geometry: feature.geometry, properties: styleFrom(feature.properties, zone, zones.length) })
    zones.push(zone)
  }
  return { zones, geojson: { type: 'FeatureCollection', features }, fetched: now }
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
      forecast.value = await fetchAvalancheForecast(controller.signal)
      error.value = ''
    } catch (e) {
      if (controller.signal.aborted) return
      console.error('[avalanche]', e)
      error.value = e instanceof Error && e.name !== 'TimeoutError' ? e.message : 'Avalanche forecasts did not load.'
    } finally {
      if (abort === controller) loading.value = false
    }
  }

  function refreshIfStale() {
    if (!enabled.value || document.visibilityState !== 'visible') return
    const fetched = forecast.value?.fetched.getTime() ?? 0
    if (Date.now() - fetched >= REFRESH_MS || error.value) void load()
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
