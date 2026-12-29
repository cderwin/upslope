import { onScopeDispose, ref, shallowRef, watch, type Ref } from 'vue'
import { fetchLatest, fetchStations, fetchVariables } from './api'
import type { Latest, Station, Variables } from './types'

/**
 * The station catalog and every station's last 24 hours, shared by everything that shows them (the stations dialog,
 * the map's stations overlay), so they're loaded once however many are open. Loaded when the first of them opens,
 * then again every `REFRESH_MS` while any is open and the page is visible (the stations loop checks every 15
 * minutes); a hidden tab catches up when shown again.
 */

/** How old what's loaded may get before it's loaded again. */
export const REFRESH_MS = 5 * 60_000
/** The summaries' window. */
export const SUMMARY_HOURS = 24

// Shallow: the overlay hands stations to MapLibre's worker, which can't clone Vue's reactive proxies, and what's
// loaded is replaced whole, never changed in place.
const variables = shallowRef<Variables | null>(null)
const stations = shallowRef<Station[]>([])
const latest = shallowRef<Latest | null>(null)
/** Why the last load failed, or ''. */
const error = ref('')
const loading = ref(false)
/** When everything was last loaded (ms), or 0: a change means there's something new. */
const loadedAt = ref(0)

/** How many open users there are. */
let users = 0
let request: AbortController | null = null
let timer: ReturnType<typeof setInterval> | undefined

async function load(): Promise<void> {
  request?.abort()
  const controller = (request = new AbortController())
  loading.value = true
  try {
    const [v, s, l] = await Promise.all([
      fetchVariables(controller.signal),
      fetchStations(controller.signal),
      fetchLatest(SUMMARY_HOURS, controller.signal),
    ])
    variables.value = v
    stations.value = s
    latest.value = l
    error.value = ''
    loadedAt.value = Date.now()
  } catch (e) {
    if (controller.signal.aborted) return
    // a failed refresh keeps showing what was loaded; it's tried again at the next check
    if (latest.value) console.warn('could not refresh the weather stations', e)
    else error.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (request === controller) loading.value = false
  }
}

function refreshIfStale() {
  if (!users || document.visibilityState !== 'visible') return
  // after a failed first load, at every check; after a failed refresh, once the next one is due
  if (Date.now() - loadedAt.value >= REFRESH_MS || error.value) void load()
}

function start() {
  timer = setInterval(refreshIfStale, 60_000)
  document.addEventListener('visibilitychange', refreshIfStale)
}

function stop() {
  clearInterval(timer)
  timer = undefined
  document.removeEventListener('visibilitychange', refreshIfStale)
  request?.abort()
  loading.value = false
}

/**
 * The shared observations, kept fresh while `active` (an open dialog, a shown overlay).
 *
 * Args:
 *   active: Whether this user needs them now.
 *
 * Returns:
 *   The catalog, the summaries and their state, and `load` to load them again now (after an error, say).
 */
export function useObservations(active: Ref<boolean>) {
  let counted = false
  function set(on: boolean) {
    if (on === counted) return
    counted = on
    users += on ? 1 : -1
    if (on && users === 1) start()
    if (!users) stop()
    if (on) refreshIfStale()
  }
  watch(active, set, { immediate: true })
  onScopeDispose(() => set(false))
  return { variables, stations, latest, error, loading, loadedAt, load }
}
