/**
 * The observations API (`/obs`). Mirrors `python/upslope/stations/spec.py` and `query.py`; see the "Observations
 * API" section of `python/README.md`. Values are metric (each variable's units) and times are Unix seconds.
 */

export type ObservationKind = 'instant' | 'sum' | 'mean' | 'max'

export interface ObservedVariable {
  /** e.g. `air_temperature` */
  id: string
  name: string
  /** e.g. `degC`, `m s-1`, `mm`, `m` */
  units: string
  kind: ObservationKind
  /** The forecast variable it compares with. */
  forecast: string | null
  valid: [number, number] | null
}

export interface Network {
  id: string
  name: string
  attribution: string
  url: string | null
}

export interface Variables {
  variables: ObservedVariable[]
  networks: Network[]
}

export interface Sensor {
  /** The variable id, or `<variable>@<label>` in a view. */
  id: string
  variable: string
  units: string
  upstream: string
  derived: boolean
  /** In a view: the station it comes from, its label there and that station's elevation. */
  station: string | null
  label: string | null
  elevation_m: number | null
}

export interface Station {
  /** `nwac-28`, `snotel-679-wa`, or a view's id. */
  id: string
  name: string
  lat: number
  lon: number
  elevation_m: number | null
  sensors: Sensor[]
  kind: 'station' | 'view'
  network: string | null
  upstream_id: string | null
  /** IANA, for display. */
  timezone: string | null
  region: string | null
  country: string | null
  operator: string | null
  active: boolean
  /** Unix seconds. */
  last_obs: number | null
  /** A view's stations. */
  stations: string[]
  /** Other networks whose upstream lists it too: `['nwac']` for a SNOTEL station NWAC uses. */
  listed_by: string[]
}

/** A sensor's values over the summary's window; fields that don't apply to its variable are left out. */
export interface SensorSummary {
  latest?: number
  latest_time?: number
  count?: number
  min?: number
  max?: number
  /** Instant variables: the newest value less the oldest. */
  change?: number
  /** Sums: the window's total. */
  total?: number
}

export interface StationLatest {
  id: string
  last_obs: number | null
  summary: Record<string, SensorSummary>
}

export interface Latest {
  generated_at: number
  hours: number
  stations: StationLatest[]
}

export interface Timeseries {
  station: string
  /** Hourly, Unix seconds, ascending. */
  times: number[]
  series: Record<string, (number | null)[]>
  units: Record<string, string>
  /** Sensor -> index into `times` -> why the value looks wrong. */
  flags: Record<string, Record<string, string>>
  attribution: string[]
}
