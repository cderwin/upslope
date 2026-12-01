import type { FeatureCollection } from 'geojson'
import type maplibregl from 'maplibre-gl'
import { token } from '@/theme/charts'
import type { AvalancheForecast } from './api'
import { DANGER_LEVELS, DANGER_TOKENS, NO_RATING_TOKEN, type AvalancheZone } from './zone'

/**
 * The avalanche layer on the map: a GeoJSON source of every zone, filled in its rating's color (gray without one,
 * nothing once expired) and outlined in the NAC map's style: black, blue around zones with no rating, and a thick red
 * at Extreme. Colors are the `--up-avy-*` tokens, read when drawn since MapLibre can't parse OKLCH; they're the same
 * in both themes.
 */

const SOURCE_ID = 'avalanche'
const FILL_ID = 'avalanche-fill'
const LINE_ID = 'avalanche-line'

const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [] }

const isExtreme: maplibregl.ExpressionSpecification = ['==', ['get', 'level'], 5]

function fillOpacity(opacity: number): maplibregl.ExpressionSpecification {
  return ['match', ['get', 'kind'], 'empty', 0, opacity]
}

/**
 * Add the (empty, hidden) zone layers; a style change drops them, so call it on every `style.load`.
 *
 * Args:
 *   map: The map.
 *   beforeId: The layer to draw them under (the basemap's labels).
 */
export function addAvalancheLayers(map: maplibregl.Map, beforeId: string | undefined): void {
  if (map.getSource(SOURCE_ID)) return
  map.addSource(SOURCE_ID, { type: 'geojson', data: EMPTY })
  // ['match', level, 1, color1, 2, color2, …, the no-rating color]
  const levelColor = [
    'match',
    ['get', 'level'],
    ...DANGER_LEVELS.flatMap((level) => [level, token(DANGER_TOKENS[level])]),
    token(NO_RATING_TOKEN),
  ] as unknown as maplibregl.ExpressionSpecification
  map.addLayer(
    {
      id: FILL_ID,
      type: 'fill',
      source: SOURCE_ID,
      layout: { visibility: 'none' },
      paint: {
        'fill-color': levelColor,
        'fill-opacity': fillOpacity(0.7),
      },
    },
    beforeId,
  )
  map.addLayer(
    {
      id: LINE_ID,
      type: 'line',
      source: SOURCE_ID,
      layout: { visibility: 'none', 'line-join': 'round' },
      paint: {
        'line-color': [
          'case',
          ['==', ['get', 'kind'], 'unrated'],
          token('--up-avy-none-line'),
          isExtreme,
          token(DANGER_TOKENS[4]),
          token('--up-avy-line'),
        ],
        'line-width': ['case', isExtreme, 3.5, 1.25],
      },
    },
    beforeId,
  )
}

/** Show a forecast's zones, or hide them (null). */
export function showAvalanche(map: maplibregl.Map, forecast: AvalancheForecast | null): void {
  const source = map.getSource<maplibregl.GeoJSONSource>(SOURCE_ID)
  if (!source) return
  source.setData(forecast?.geojson ?? EMPTY)
  for (const id of [FILL_ID, LINE_ID]) map.setLayoutProperty(id, 'visibility', forecast ? 'visible' : 'none')
}

/** The zones' fill opacity (0–1), the layer's opacity control; outlines stay opaque. */
export function setAvalancheOpacity(map: maplibregl.Map, opacity: number): void {
  if (map.getLayer(FILL_ID)) map.setPaintProperty(FILL_ID, 'fill-opacity', fillOpacity(opacity))
}

/** The zone under a point on the screen (unfilled ones too), or null. */
export function zoneAt(
  map: maplibregl.Map,
  point: maplibregl.PointLike,
  forecast: AvalancheForecast | null,
): AvalancheZone | null {
  if (!forecast || !map.getLayer(FILL_ID)) return null
  const [feature] = map.queryRenderedFeatures(point, { layers: [FILL_ID] })
  const index = feature?.properties?.zone
  return typeof index === 'number' ? (forecast.zones[index] ?? null) : null
}
