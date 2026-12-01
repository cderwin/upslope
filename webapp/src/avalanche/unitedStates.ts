import type { FeatureCollection, MultiPolygon, Polygon } from 'geojson'
import { getJson, type AvalancheZone, type DangerLevel, type ZoneSet, type ZoneStatus } from './zone'

/**
 * US forecast zones, from the National Avalanche Center's public API (avalanche.org): one call returns every zone's
 * polygon and current rating. See https://github.com/NationalAvalancheCenter/Avalanche.org-Public-API-Docs.
 */

export const MAP_LAYER_URL = 'https://api.avalanche.org/v2/public/products/map-layer'

/** A zone's properties as the API sends them (the ones used). */
interface ZoneProperties {
  name: string
  center: string
  center_link: string | null
  off_season: boolean | null
  danger_level: number
  /** The forecast (or summary) on the center's site. */
  link: string | null
  /** Naive ISO times, in UTC. */
  start_date: string | null
  end_date: string | null
  warning: { product: unknown } | null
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
    centerUrl: p.center_link || null,
    url: p.link || null,
    status,
    level: status === 'rated' ? (p.danger_level as DangerLevel) : null,
    issued: parseTime(p.start_date),
    expires,
    warning: Boolean(p.warning?.product),
  }
}

/** Every US zone, rated as of `now`. */
export async function fetchUnitedStates(signal: AbortSignal, now: Date): Promise<ZoneSet> {
  const data = await getJson<FeatureCollection<Polygon | MultiPolygon | null, ZoneProperties>>(
    MAP_LAYER_URL,
    'US avalanche forecasts',
    signal,
  )
  const set: ZoneSet = { zones: [], geometries: [] }
  for (const feature of data.features) {
    if (!feature.geometry || !feature.properties) continue
    set.zones.push(zoneFrom(feature.properties, now))
    set.geometries.push(feature.geometry)
  }
  return set
}
