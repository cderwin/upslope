/** `[longitude, latitude]` */
export type LngLat = [number, number]

// --- server responses

/** A model run and its folder: `<base>/data/<model>/<path>/manifest.json` (python `RunRef`). */
export interface RunRef {
  /** Initialization time (ISO 8601, UTC). */
  initialized: string
  /** e.g. `2026/10/29/0000Z` */
  path: string
}

/** python `ModelStatus`. */
export interface ModelStatus {
  id: string
  name: string
  /** Ids of the layers (variables) the model's map shows. */
  layers: string[]
  /** Newest run drawn, if any. */
  latest: RunRef | null
  /** Kept runs with a manifest, newest first. */
  runs: RunRef[]
}

/** What the sync's last check did for one model (python `ModelSyncStatus`). */
export interface ModelSyncStatus {
  id: string
  /** `skipped`: it can't sync now (still busy, or no annotations are published). */
  state: 'ok' | 'skipped' | 'failed'
  /** Runs archived in the check, e.g. `2026-11-08 00Z`. */
  archived: string[]
  /** The run whose map was drawn in the check, if any. */
  drawn: string | null
  frames: number
  error: string | null
  warnings: string[]
  seconds: number
}

/** The sync's health (python `SyncStatus`). */
export interface SyncStatus {
  state: 'running' | 'ok' | 'failed'
  check: number
  started_at: string
  overdue_after: string
  finished_at: string | null
  next_check_at: string | null
  last_success_at: string | null
  consecutive_failures: number
  error: string | null
  models: ModelSyncStatus[]
}

/** Something layers show, whichever model they come from (python `VariableConfig`). */
export interface Variable {
  /** The id of every layer showing it, e.g. `freezing-level`. */
  id: string
  name: string
  /** Its group: a button on the map's layer rail, e.g. `Snow`. */
  group: string | null
  /** Its label among its group's layers, e.g. `Depth`. */
  short: string
}

/** `GET <base>/status` (python `ForecastStatus`). */
export interface ForecastStatus {
  models: ModelStatus[]
  /** In display order. */
  variables: Variable[]
  /** Model to show when the viewer hasn't picked one, or theirs lacks a variable. */
  default_model: string | null
  /** `[west, south, east, north]` of the area point forecasts cover; null without gridded models. */
  domain: [number, number, number, number] | null
  /** Base URL of the forecast files (manifests and frames) in the public bucket. */
  data_url: string
  /** The sync's last check; null before its first. */
  sync: SyncStatus | null
  /** The sync should have checked again by now: it's stuck or down. */
  sync_overdue: boolean
}

/** python `Frame`. */
export interface RunFrame {
  hour: number
  /** Valid time (ISO 8601, UTC). */
  valid: string
  /** The frame's tiles (a PMTiles archive), relative to the run's folder. */
  tiles: string
  /** Its value tiles (see `ValueEncoding`), relative to the run's folder; null without numbers. */
  values: string | null
}

/** One color of a layer's scale (python `LegendStop`). */
export interface LegendStop {
  /** Value the color starts at, in the legend's units. */
  value: number
  /** CSS hex color. */
  color: string
}

/** How to read a layer's colors (python `Legend`); absent for images that carry their own (UW WRF). */
export interface Legend {
  /** e.g. `°F` */
  units: string
  /** Increasing; each color applies from its value up to the next one's. */
  stops: LegendStop[]
  decimals: number
  /** The stops are fine steps along a ramp: draw a gradient, labelled at `ticks` (absent in older manifests). */
  continuous?: boolean
  ticks?: number[] | null
}

/**
 * How a layer's value tiles store numbers (python `ValueEncoding`): lossless WebP tiles at one zoom (`zoom`),
 * where a pixel with alpha 0 has no data and otherwise holds `n = red * 256 + green`, the value
 * `(n - 32768) * scale + offset`.
 */
export interface ValueEncoding {
  scale: number
  offset: number
  /** The zoom the value tiles are at (the grid's own resolution). */
  zoom: number
}

/** python `RunLayer`. */
export interface RunLayer {
  id: string
  name: string
  /** Annotation maptype (UW WRF only); frames without one can't be promoted for annotation. */
  maptype: string | null
  fingerprint: string
  /** Every hour the layer has. */
  hours: number[]
  /** `[west, south, east, north]` of its tiles, in degrees. */
  bounds: [number, number, number, number]
  minzoom: number
  /** The deepest zoom its tiles have; the map stretches them beyond it. */
  maxzoom: number
  /** Outline of the frames' data (the source grid's edges), clockwise from the top-left. */
  extent: LngLat[]
  frames: RunFrame[]
  legend: Legend | null
  values: ValueEncoding | null
}

/** A run's `manifest.json` (python `RunManifest`). */
export interface RunManifest {
  model: string
  name: string
  initialized: string
  registration_revision: number | null
  updated_at: string
  layers: RunLayer[]
  /** Credit for the data, shown on the map. */
  attribution?: string | null
}

// --- what the map shows

export interface ForecastFrame {
  hour: number
  /** URL of the frame's tiles (a PMTiles archive). */
  url: string
  /** URL of the frame's value tiles, if the layer has numbers to show under the cursor. */
  valuesUrl: string | null
}

/** One layer of one model run, ready for the map. */
export interface ForecastLayer {
  /** Model id, e.g. `uwwrf_4km`. */
  model: string
  modelName: string
  /** Layer id, e.g. `surface-temp`. */
  id: string
  name: string
  /** Model run initialization time (ISO 8601, UTC). */
  initialized: string
  /** Whether the run is the model's latest. */
  latest: boolean
  /** `[west, south, east, north]` of its tiles, in degrees. */
  bounds: [number, number, number, number]
  minzoom: number
  maxzoom: number
  /** Outline of the frames' data (the source grid's edges). */
  extent: LngLat[]
  /** Sorted by hour. */
  frames: ForecastFrame[]
  /** Hours the layer has. */
  hours: number[]
  /** Annotation maptype (UW WRF only). */
  maptype: string | null
  legend: Legend | null
  /** Encoding of the frames' value tiles, if they have them. */
  values: ValueEncoding | null
  attribution: string | null
}
