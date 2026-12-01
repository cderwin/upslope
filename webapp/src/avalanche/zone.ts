import type { MultiPolygon, Polygon } from 'geojson'
import considerableIcon from '@/assets/avalanche/3-considerable.svg'
import extremeIcon from '@/assets/avalanche/5-extreme.svg'
import highIcon from '@/assets/avalanche/4-high.svg'
import lowIcon from '@/assets/avalanche/1-low.svg'
import moderateIcon from '@/assets/avalanche/2-moderate.svg'
import noRatingIcon from '@/assets/avalanche/no-rating.svg'

/** What every source's zones have in common: the danger scale, and the zone the map and its popup show. */

/** Each request gives up after this long. */
export const TIMEOUT_MS = 15_000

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

/** The scale's colors (`--up-avy-*`), the same for every country's zones. */
export const DANGER_TOKENS: Record<DangerLevel, string> = {
  1: '--up-avy-1',
  2: '--up-avy-2',
  3: '--up-avy-3',
  4: '--up-avy-4',
  5: '--up-avy-5',
}
export const NO_RATING_TOKEN = '--up-avy-none'

/** The scale's icons (the danger scale repo's web SVGs, in `src/assets/avalanche/`). */
export const DANGER_ICONS: Record<DangerLevel, string> = {
  1: lowIcon,
  2: moderateIcon,
  3: considerableIcon,
  4: highIcon,
  5: extremeIcon,
}
export const NO_RATING_ICON = noRatingIcon

/**
 * Why a zone has its rating: rated, no rating published (summaries only, or early season), a rating that has
 * expired (never shown, as the US API asks), or the center is closed for the season.
 */
export type ZoneStatus = 'rated' | 'no-rating' | 'expired' | 'off-season'

/** What a zone's popup shows that the map's data may lack (Avalanche Canada's are in each region's bulletin). */
export interface ZoneDetails {
  issued: Date | null
  expires: Date | null
  centerUrl: string | null
}

/** One forecast zone, as the map and its popup show it. */
export interface AvalancheZone extends ZoneDetails {
  name: string
  /** Who forecasts it, e.g. `Northwest Avalanche Center` or `Parks Canada`. */
  center: string
  /** The zone's forecast on its center's site. */
  url: string | null
  status: ZoneStatus
  /** The danger rating shown; null unless `status` is `rated`. */
  level: DangerLevel | null
  /** An avalanche warning is in effect. */
  warning: boolean
  /** Fetches the details the map's data lacks, if any; the rest of the zone is complete without it. */
  loadDetails?: (signal: AbortSignal) => Promise<ZoneDetails>
}

/** A source's zones and their outlines, in the same order. */
export interface ZoneSet {
  zones: AvalancheZone[]
  geometries: (Polygon | MultiPolygon)[]
}

/** e.g. `2 – Moderate`, or why there's no rating. */
export function ratingLabel(zone: AvalancheZone): string {
  if (zone.level) return `${zone.level} – ${DANGER_LABELS[zone.level]}`
  if (zone.status === 'expired') return 'Rating expired'
  if (zone.status === 'off-season') return 'Off season'
  return 'No rating'
}

/** A fetch that gives up after `TIMEOUT_MS`, parsed as JSON. */
export async function getJson<T>(url: string, what: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal: AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]) })
  if (!response.ok) throw new Error(`Could not load ${what} (${response.status} ${response.statusText})`)
  return (await response.json()) as T
}

