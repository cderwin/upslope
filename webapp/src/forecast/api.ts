import type { ForecastLayer, ForecastStatus, ModelStatus, RunManifest, RunRef } from './types'
import type { PointForecast } from '@/pointForecast/types'

/**
 * The upslope server's forecast API, fetched at runtime and never bundled. In development, vite proxies
 * it to a running server (`just up`).
 */
export const FORECAST_BASE_URL = (import.meta.env.VITE_FORECAST_BASE_URL ?? '/fx').replace(/\/+$/, '')

/** Where a status says forecast files are: the public bucket's `forecasts/`, which the browser reads directly. */
export function dataBaseUrl(status: ForecastStatus): string {
  return status.data_url.replace(/\/+$/, '')
}

function dataUrl(base: string, path: string): string {
  return `${base}/${path.split('/').map(encodeURIComponent).join('/')}`
}

async function getJson<T>(url: string, what: string, signal: AbortSignal | null): Promise<T> {
  const response = await fetch(url, { signal, cache: 'no-cache' })
  if (!response.ok) throw new Error(`Could not load ${what} (${response.status} ${response.statusText})`)
  return (await response.json()) as T
}

export function fetchStatus(signal: AbortSignal | null = null): Promise<ForecastStatus> {
  return getJson<ForecastStatus>(`${FORECAST_BASE_URL}/status`, 'the forecast status', signal)
}

/**
 * Every archived model's forecast at a point; with `interpolate`, the hours between each model's values filled in.
 * `elevation` (metres) replaces the server's elevation model, e.g. for a point the viewer knows better.
 */
export function fetchPointForecast(
  lat: number,
  lon: number,
  { elevation = null, interpolate = true }: { elevation?: number | null; interpolate?: boolean } = {},
  signal: AbortSignal | null = null,
): Promise<PointForecast> {
  const params = new URLSearchParams({ lat: String(lat), lon: String(lon) })
  if (interpolate) params.set('interpolate', 'true')
  if (elevation !== null) params.set('elevation', String(elevation))
  return getJson<PointForecast>(`${FORECAST_BASE_URL}/point?${params}`, 'the point forecast', signal)
}

/** A run's manifest, from `base` (see `dataBaseUrl`). */
export function fetchRunManifest(base: string, model: string, run: RunRef, signal: AbortSignal | null = null): Promise<RunManifest> {
  return getJson<RunManifest>(dataUrl(base, `${model}/${run.path}/manifest.json`), `the ${model} ${run.path} manifest`, signal)
}

// --- the ?run= URL parameter: a run's initialization time (`2026-10-29T00Z`)

const RUN_PARAM = /^(\d{4})-(\d{2})-(\d{2})T(\d{2})(?::?(\d{2}))?Z?$/

/** Which run a `?run=` value asks for: a run folder (`2026/10/29/0000Z`), or null if it isn't one. */
export function runPathFromParam(value: string): string | null {
  const match = RUN_PARAM.exec(value)
  if (!match) return null
  const [, year, month, day, hour, minute = '00'] = match
  return `${year}/${month}/${day}/${hour}${minute}Z`
}

/** The `?run=` value for a run: `2026-10-29T00Z`, or `2026-10-29T00:30Z` off the hour. */
export function runParam(run: RunRef): string {
  const [year, month, day, time] = run.path.split('/')
  const hour = time.slice(0, 2)
  const minute = time.slice(2, 4)
  return `${year}-${month}-${day}T${hour}${minute === '00' ? '' : `:${minute}`}Z`
}

/** The run of `model` to show: the one `runPath` names, else the latest. Null if there's none. */
export function selectRun(model: ModelStatus, runPath: string | null): RunRef | null {
  if (runPath === null) return model.latest
  return model.runs.find((run) => run.path === runPath) ?? null
}

/** Map-ready layers of a run, with frame URLs under `base` (see `dataBaseUrl`); layers without frames are left out. */
export function runLayers(base: string, manifest: RunManifest, run: RunRef, model: ModelStatus): ForecastLayer[] {
  const layers: ForecastLayer[] = []
  for (const layer of manifest.layers) {
    // a layer in an older format (no tile bounds; frames are images) shows nothing until the sync redraws its run
    if (!layer.frames.length || !layer.bounds) continue
    layers.push({
      model: manifest.model,
      modelName: manifest.name,
      id: layer.id,
      name: layer.name,
      initialized: manifest.initialized,
      latest: model.latest?.path === run.path,
      bounds: layer.bounds,
      minzoom: layer.minzoom,
      maxzoom: layer.maxzoom,
      extent: layer.extent,
      frames: layer.frames
        .map((frame) => ({
          hour: frame.hour,
          url: dataUrl(base, `${manifest.model}/${run.path}/${frame.tiles}`),
          valuesUrl: frame.values ? dataUrl(base, `${manifest.model}/${run.path}/${frame.values}`) : null,
        }))
        .sort((a, b) => a.hour - b.hour),
      hours: layer.hours,
      maptype: layer.maptype,
      legend: layer.legend,
      values: layer.values,
      attribution: manifest.attribution ?? null,
    })
  }
  return layers
}

/** e.g. `Oct 22 06Z`, the convention for model run times. */
export function runLabel(initialized: string): string {
  const date = new Date(initialized)
  if (Number.isNaN(date.getTime())) return ''
  const parts = RUN_FORMAT.formatToParts(date)
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value ?? ''
  return `${part('month')} ${part('day')} ${part('hour')}Z`
}

const RUN_FORMAT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'UTC',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  hourCycle: 'h23',
})

/** How long ago a time was, roughly: `just now`, `12 min ago`, `3 h ago`. */
export function ago(time: string | null, now: number = Date.now()): string {
  if (!time) return 'never'
  const minutes = Math.round((now - new Date(time).getTime()) / 60_000)
  if (minutes < 1) return 'just now'
  if (minutes < 90) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`
}
