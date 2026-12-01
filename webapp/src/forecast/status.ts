import { computed, reactive } from 'vue'
import { fetchStatus } from './api'
import type { ForecastStatus } from './types'

/**
 * The forecast status shared by the map's menu (its status dot), the Model runs dialog and the map: whoever fetches it
 * last (the app's refresh every minute, the dialog when it opens, the map when it loads) updates it for all.
 */

const state = reactive({
  status: null as ForecastStatus | null,
  error: '',
  /** Whether the Model runs dialog is open. */
  dialogOpen: false,
})

export const forecastStatus = state

export function setStatus(status: ForecastStatus): void {
  state.status = status
  state.error = ''
}

let abort: AbortController | undefined

/** Fetch the status now; a failure keeps the last one and records the error. */
export async function refreshStatus(): Promise<void> {
  abort?.abort()
  abort = new AbortController()
  const { signal } = abort
  try {
    setStatus(await fetchStatus(signal))
  } catch (e) {
    if (!signal.aborted) state.error = e instanceof Error ? e.message : String(e)
  }
}

export function openRunStatus(): void {
  state.dialogOpen = true
}

export type StatusTone = 'success' | 'info' | 'warning' | 'danger' | 'secondary'

/** The status dot's color: red if the sync's last check failed for a model, amber if it's overdue or skipped a
 * model, grey if unknown. */
export const statusTone = computed<StatusTone>(() => {
  if (!state.status) return state.error ? 'danger' : 'secondary'
  const sync = state.status.sync
  if (!sync) return 'secondary'
  if (sync.error || sync.models.some((model) => model.state === 'failed')) return 'danger'
  if (state.status.sync_overdue || sync.models.some((model) => model.state === 'skipped')) return 'warning'
  if (sync.state === 'running') return 'info'
  return 'success'
})

const TONE_LABELS: Record<StatusTone, string> = {
  success: 'every model is up to date',
  info: 'checking for new runs',
  warning: 'the sync is behind',
  danger: 'a model failed to sync',
  secondary: 'status not loaded yet',
}

export const statusLabel = computed(() =>
  state.error && !state.status ? `Model runs: ${state.error}` : `Model runs: ${TONE_LABELS[statusTone.value]}`,
)
