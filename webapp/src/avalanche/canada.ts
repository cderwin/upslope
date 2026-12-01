import type { FeatureCollection, MultiPolygon, Polygon } from 'geojson'
import { getJson, type AvalancheZone, type DangerLevel, type ZoneDetails, type ZoneSet } from './zone'

/**
 * Canadian forecast regions, from Avalanche Canada's public API (https://avalanche.ca/api-docs), which also carries
 * Parks Canada's, Kananaskis' and Avalanche Québec's. The regions' polygons (`areas`) and their ratings
 * (`metadata`) are separate calls, joined on the area id; issue and expiry times are only in each region's bulletin
 * (`products/<id>`), fetched when its popup opens.
 */

const BASE_URL = 'https://avcan-services-api.prod.avalanche.ca/forecasts/en'
const HOME_URL = 'https://avalanche.ca'

/** A rating's value: the scale's five levels, or `norating`, `earlyseason` or `spring` without one. */
type Rating = string

/** One region in `metadata` (the fields used). */
interface Metadata {
  product: { id: string; title: string }
  area: { id: string; name: string }
  owner: { display: string; url: string }
  /** The region's forecast on avalanche.ca. */
  url: string
  /**
   * The ratings by elevation band (alpine, treeline, below treeline) for each window of the forecast: today, the
   * next days, then an open-ended `norating`.
   */
  icons: { from: string; to: string; ratings: Record<'alp' | 'tln' | 'btl', Rating> }[]
}

interface Product {
  owner: { url: string }
  report: { dateIssued: string | null; validUntil: string | null }
}

const LEVELS: Record<string, DangerLevel> = { low: 1, moderate: 2, considerable: 3, high: 4, extreme: 5 }

function parseTime(value: string | null): Date | null {
  if (!value) return null
  const time = new Date(value)
  return Number.isNaN(time.getTime()) ? null : time
}

/** An owner's `url` is sometimes just its name. */
function asUrl(value: string | null | undefined): string | null {
  return value && /^https?:\/\//.test(value) ? value : null
}

/**
 * A region's rating now: the highest of its elevation bands' in the window covering now, as on the NAC's map.
 * A forecast with no window covering now has expired.
 */
function zoneFrom(meta: Metadata, now: Date): AvalancheZone {
  const window = meta.icons.find((icon) => new Date(icon.from) <= now && now < new Date(icon.to))
  const levels = window ? Object.values(window.ratings).map((rating) => LEVELS[rating] ?? 0) : []
  const level = (Math.max(0, ...levels) || null) as DangerLevel | null
  return {
    name: meta.area.name || meta.product.title,
    center: meta.owner.display,
    centerUrl: asUrl(meta.owner.url),
    url: meta.url || null,
    status: !window ? 'expired' : level ? 'rated' : 'no-rating',
    level,
    issued: null,
    expires: null,
    warning: false,
    loadDetails: async (signal): Promise<ZoneDetails> => {
      const product = await getJson<Product>(
        `${BASE_URL}/products/${encodeURIComponent(meta.product.id)}`,
        'the forecast',
        signal,
      )
      return {
        issued: parseTime(product.report.dateIssued),
        expires: parseTime(product.report.validUntil),
        centerUrl: asUrl(product.owner.url) ?? asUrl(meta.owner.url) ?? HOME_URL,
      }
    },
  }
}

/** Every Canadian region, rated as of `now`. */
export async function fetchCanada(signal: AbortSignal, now: Date): Promise<ZoneSet> {
  const [areas, metadata] = await Promise.all([
    getJson<FeatureCollection<Polygon | MultiPolygon | null>>(`${BASE_URL}/areas`, 'Canadian forecast regions', signal),
    getJson<Metadata[]>(`${BASE_URL}/metadata`, 'Canadian avalanche forecasts', signal),
  ])
  const geometry = new Map(areas.features.map((feature) => [String(feature.id), feature.geometry]))
  const set: ZoneSet = { zones: [], geometries: [] }
  for (const meta of metadata) {
    const shape = geometry.get(meta.area.id)
    if (!shape) continue
    set.zones.push(zoneFrom(meta, now))
    set.geometries.push(shape)
  }
  return set
}
