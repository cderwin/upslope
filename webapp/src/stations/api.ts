import { ago } from '@/forecast/api'
import type { Latest, Station, Timeseries, Variables } from './types'

export { distanceMi } from '@/soundings/api'

/**
 * Weather station observations from the server (`/obs`), which reads every network's upstream, normalizes it and
 * keeps it; the webapp only shows what it's given.
 */

export const OBS_BASE_URL = '/obs'

async function getJson<T>(path: string, what: string, signal: AbortSignal | null): Promise<T> {
  const response = await fetch(`${OBS_BASE_URL}${path}`, { signal })
  if (!response.ok) throw new Error(`Could not load ${what} (${response.status} ${response.statusText})`)
  return (await response.json()) as T
}

export function fetchVariables(signal: AbortSignal | null = null): Promise<Variables> {
  return getJson<Variables>('/variables', 'the station variables', signal)
}

export async function fetchStations(signal: AbortSignal | null = null): Promise<Station[]> {
  return (await getJson<{ stations: Station[] }>('/stations', 'the weather stations', signal)).stations
}

export function fetchLatest(hours: number, signal: AbortSignal | null = null): Promise<Latest> {
  return getJson<Latest>(`/latest?hours=${hours}`, 'the latest observations', signal)
}

/** The URL of a station's hourly series from `start` to `end` (Unix seconds), as JSON or CSV. */
export function timeseriesUrl(station: string, start: number, end: number, format: 'json' | 'csv' = 'json'): string {
  const params = new URLSearchParams({ start: String(start), end: String(end) })
  if (format === 'csv') params.set('format', 'csv')
  return `${OBS_BASE_URL}/stations/${encodeURIComponent(station)}/timeseries?${params}`
}

export async function fetchTimeseries(
  station: string,
  start: number,
  end: number,
  signal: AbortSignal | null = null,
): Promise<Timeseries> {
  const response = await fetch(timeseriesUrl(station, start, end), { signal })
  if (!response.ok) throw new Error(`Could not load ${station}'s observations (${response.status} ${response.statusText})`)
  return (await response.json()) as Timeseries
}

/** `5 min ago`, `3 h ago`, `2 days ago` for a Unix time; `never` for none. */
export function agoSeconds(time: number | null, now: number = Date.now()): string {
  return ago(time === null ? null : new Date(time * 1000).toISOString(), now)
}

/** A station that hasn't reported for this long is shown as stale. */
export const STALE_SECONDS = 3 * 3600
