import type { FeatureCollection, Point } from 'geojson'
import type maplibregl from 'maplibre-gl'
import { token } from '@/theme/charts'
import { STALE_SECONDS } from './api'
import type { Latest, Station } from './types'

/**
 * The stations overlay on the map: a dot per weather station, colored by its kind (for now its network), hollow once
 * it's stale. A site (a view of several stations) is one dot, in place of its stations'. Drawn over everything, the
 * basemap's labels too, so no label hides a station. Colors are the `--up-station-*` tokens, read when drawn since
 * MapLibre can't parse OKLCH; they're the same in both themes.
 */

const SOURCE_ID = 'stations'
const LAYER_ID = 'stations-dot'
/** How far from a dot (px) the pointer still finds it: the dots are small, and fingers aren't. */
const HIT_PX = 6

/** What a dot's color says about its station. */
export type MarkerKind = 'nwac' | 'snotel' | 'other'

/** The color of each marker kind, as a token. */
export const MARKER_TOKENS: Record<MarkerKind, string> = {
  nwac: '--up-station-nwac',
  snotel: '--up-station-snotel',
  other: '--up-station-other',
}

/** The marker kinds the legend lists, with their names. */
export const MARKER_LABELS: { kind: MarkerKind; label: string }[] = [
  { kind: 'nwac', label: 'NWAC' },
  { kind: 'snotel', label: 'SNOTEL' },
]

interface DotProperties {
  id: string
  kind: MarkerKind
  stale: boolean
}

export type StationDots = FeatureCollection<Point, DotProperties>

const EMPTY: StationDots = { type: 'FeatureCollection', features: [] }

/**
 * A station's dot color: by network, a site by its stations'. This is the one place to change to color by what a
 * station measures (precipitation, wind or both) instead.
 */
export function markerKind(station: Station, byId: Map<string, Station>): MarkerKind {
  const network = station.kind === 'view' ? byId.get(station.stations[0] ?? '')?.network : station.network
  return network === 'nwac' || network === 'snotel' ? network : 'other'
}

/**
 * The dots: every active station, except those a site shows (it gets one dot for them all).
 *
 * Args:
 *   stations: The catalog, views included.
 *   latest: Every station's summary, for when each last reported; null until loaded.
 */
export function stationDots(stations: Station[], latest: Latest | null): StationDots {
  const byId = new Map(stations.map((station) => [station.id, station]))
  const inSite = new Set(stations.filter((s) => s.kind === 'view').flatMap((s) => s.stations))
  const lastObs = new Map((latest?.stations ?? []).map((s) => [s.id, s.last_obs]))
  const now = latest?.generated_at ?? Date.now() / 1000
  return {
    type: 'FeatureCollection',
    features: stations
      .filter((station) => station.active && !inSite.has(station.id))
      .map((station) => {
        const last = lastObs.get(station.id) ?? station.last_obs
        return {
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [station.lon, station.lat] },
          properties: {
            id: station.id,
            kind: markerKind(station, byId),
            stale: last === null || now - last > STALE_SECONDS,
          },
        }
      }),
  }
}

/** Add the (empty, hidden) dots, over everything; a style change drops them, so call it on every `style.load`. */
export function addStationLayers(map: maplibregl.Map): void {
  if (map.getSource(SOURCE_ID)) return
  map.addSource(SOURCE_ID, { type: 'geojson', data: EMPTY })
  // ['match', kind, 'nwac', color, 'snotel', color, the other color]
  const kindColor = [
    'match',
    ['get', 'kind'],
    'nwac',
    token(MARKER_TOKENS.nwac),
    'snotel',
    token(MARKER_TOKENS.snotel),
    token(MARKER_TOKENS.other),
  ] as unknown as maplibregl.ExpressionSpecification
  const stale: maplibregl.ExpressionSpecification = ['get', 'stale']
  const ink = token('--up-overlay-ink')
  map.addLayer({
    id: LAYER_ID,
    type: 'circle',
    source: SOURCE_ID,
    layout: { visibility: 'none' },
    paint: {
      // bigger as the map zooms in, where there's room
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 3.5, 8, 5, 12, 7],
      // a stale station is hollow: a white dot ringed in its color
      'circle-color': ['case', stale, ink, kindColor],
      'circle-stroke-color': ['case', stale, kindColor, ink],
      'circle-stroke-width': ['case', stale, 2, 1.5],
      'circle-pitch-alignment': 'map',
    },
  })
}

/** Show the dots, or hide them (null). */
export function showStations(map: maplibregl.Map, dots: StationDots | null): void {
  const source = map.getSource<maplibregl.GeoJSONSource>(SOURCE_ID)
  if (!source) return
  source.setData(dots ?? EMPTY)
  map.setLayoutProperty(LAYER_ID, 'visibility', dots ? 'visible' : 'none')
}

/** The id of the station whose dot is nearest a point on the screen, within a few pixels; null for none. */
export function stationAt(map: maplibregl.Map, point: { x: number; y: number }): string | null {
  if (!map.getLayer(LAYER_ID) || map.getLayoutProperty(LAYER_ID, 'visibility') === 'none') return null
  const box: [maplibregl.PointLike, maplibregl.PointLike] = [
    [point.x - HIT_PX, point.y - HIT_PX],
    [point.x + HIT_PX, point.y + HIT_PX],
  ]
  let nearest: string | null = null
  let best = Infinity
  for (const feature of map.queryRenderedFeatures(box, { layers: [LAYER_ID] })) {
    const [lon, lat] = (feature.geometry as Point).coordinates
    const at = map.project([lon, lat])
    const distance = (at.x - point.x) ** 2 + (at.y - point.y) ** 2
    const id = feature.properties?.id
    if (typeof id === 'string' && distance < best) {
      best = distance
      nearest = id
    }
  }
  return nearest
}
