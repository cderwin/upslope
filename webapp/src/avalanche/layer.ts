import type { FeatureCollection } from 'geojson'
import type maplibregl from 'maplibre-gl'
import { token } from '@/theme/charts'
import type { AvalancheForecast, AvalancheZone } from './api'

/** The avalanche zones on the map: a GeoJSON source, filled and outlined in each zone's colors from the API. */

const SOURCE_ID = 'avalanche'
const FILL_ID = 'avalanche-fill'
const LINE_ID = 'avalanche-line'
// The NAC's style: a thick red outline at Extreme, where the fill is near black. MapLibre can't parse OKLCH, so the
// token is read when drawn.
const EXTREME_TOKEN = '--up-avy-extreme'

const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [] }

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
  map.addLayer(
    {
      id: FILL_ID,
      type: 'fill',
      source: SOURCE_ID,
      layout: { visibility: 'none' },
      paint: { 'fill-color': ['get', 'fill'], 'fill-opacity': ['get', 'fillOpacity'] },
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
        'line-color': ['case', ['get', 'extreme'], token(EXTREME_TOKEN), ['get', 'stroke']],
        'line-width': ['case', ['get', 'extreme'], 3.5, 1.25],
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

/** The zone under a point on the screen (expired zones too, which aren't filled), or null. */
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
