import { reactive, readonly, watch } from 'vue'

/**
 * Viewer preferences, kept in localStorage. Losing them (private windows,
 * cleared site data) only resets them to their defaults.
 */

const STORAGE_KEY = 'upslope-settings'

export const FRAME_INTERVAL_DEFAULT_MS = 2000
export const FRAME_INTERVAL_MIN_MS = 250
export const FRAME_INTERVAL_MAX_MS = 4000

/** Imperial: °F, ft, in, mph. Metric: °C, m, mm, m/s. */
export type Units = 'imperial' | 'metric'

/** Where the map was last looking: its centre (`[lon, lat]`) and zoom. */
export interface MapView {
  center: [number, number]
  zoom: number
}

interface Settings {
  /** Playback delay between forecast frames. */
  frameIntervalMs: number
  /** Model the map opens on, and switches to when the current one lacks a variable; null for the server's default. */
  defaultModel: string | null
  /** Drape the map over 3D terrain (the camera only tilts when the viewer tilts it). */
  terrain: boolean
  /** The map's control panel is collapsed to the valid time and playback buttons. */
  controlsCollapsed: boolean
  /** Units for point forecasts (the server sends metric). */
  units: Units
  /** Where the map was last looking, so it opens there again; null for the default view. */
  mapView: MapView | null
  /** The map's base: satellite imagery under the topo map's lines and labels, or the topo map alone. */
  satellite: boolean
  /** The layer last shown from each of the layer rail's groups (by group name), so a group's button goes back to it. */
  groupLayers: Record<string, string>
  /** Weather stations are drawn over the map, as dots. */
  stationsOverlay: boolean
}

function clampInterval(ms: number): number {
  if (!Number.isFinite(ms)) return FRAME_INTERVAL_DEFAULT_MS
  return Math.min(Math.max(ms, FRAME_INTERVAL_MIN_MS), FRAME_INTERVAL_MAX_MS)
}

function readStored(): Settings {
  const settings: Settings = {
    frameIntervalMs: FRAME_INTERVAL_DEFAULT_MS,
    defaultModel: null,
    terrain: false,
    controlsCollapsed: false,
    units: 'imperial',
    mapView: null,
    satellite: true,
    groupLayers: {},
    stationsOverlay: false,
  }
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as Partial<Settings>
    if (typeof stored.frameIntervalMs === 'number') settings.frameIntervalMs = clampInterval(stored.frameIntervalMs)
    if (typeof stored.defaultModel === 'string') settings.defaultModel = stored.defaultModel
    if (typeof stored.terrain === 'boolean') settings.terrain = stored.terrain
    if (typeof stored.controlsCollapsed === 'boolean') settings.controlsCollapsed = stored.controlsCollapsed
    if (stored.units === 'imperial' || stored.units === 'metric') settings.units = stored.units
    if (typeof stored.satellite === 'boolean') settings.satellite = stored.satellite
    if (typeof stored.stationsOverlay === 'boolean') settings.stationsOverlay = stored.stationsOverlay
    if (stored.groupLayers && typeof stored.groupLayers === 'object') {
      for (const [group, layer] of Object.entries(stored.groupLayers)) {
        if (typeof layer === 'string') settings.groupLayers[group] = layer
      }
    }
    const view = stored.mapView
    if (
      view &&
      Array.isArray(view.center) &&
      view.center.length === 2 &&
      view.center.every(Number.isFinite) &&
      Number.isFinite(view.zoom)
    ) {
      settings.mapView = { center: [view.center[0], view.center[1]], zoom: view.zoom }
    }
  } catch {
    // Unreadable or blocked storage: use the defaults.
  }
  return settings
}

const state = reactive(readStored())

watch(state, (next) => {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
  } catch {
    // Not persisted; the setting still applies to this page.
  }
})

export const settings = readonly(state)

export function setFrameInterval(ms: number): void {
  state.frameIntervalMs = clampInterval(ms)
}

/** Null uses the server's default model. */
export function setDefaultModel(model: string | null): void {
  state.defaultModel = model || null
}

export function setTerrain(enabled: boolean): void {
  state.terrain = enabled
}

export function setControlsCollapsed(collapsed: boolean): void {
  state.controlsCollapsed = collapsed
}

export function setUnits(units: Units): void {
  state.units = units
}

export function setMapView(view: MapView): void {
  state.mapView = view
}

export function setSatellite(enabled: boolean): void {
  state.satellite = enabled
}

export function setStationsOverlay(enabled: boolean): void {
  state.stationsOverlay = enabled
}

export function setGroupLayer(group: string, layer: string): void {
  state.groupLayers[group] = layer
}

/** Whether the Settings dialog is open: the map's Settings button opens it. */
export const settingsDialog = reactive({ open: false })

export function openSettings(): void {
  settingsDialog.open = true
}
