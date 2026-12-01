import { computed, watch, type ComputedRef, type WritableComputedRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'

/**
 * A dialog over the map that is open while the URL has `?<name>` (`?about`, `?soundings=KOTX`, `?point=47.1,-121.4`),
 * so it can be linked to and reloaded, and Back closes it.
 */
export interface QueryDialog<T> {
  /** The parameter's value, parsed; null while it's absent or doesn't parse (the dialog is closed). */
  value: ComputedRef<T | null>
  /** Whether the dialog is open; setting it false closes it (going back, if this page opened it). */
  open: WritableComputedRef<boolean>
  /** Open the dialog with a raw value ('' for a bare `?<name>`), as a new history entry so Back closes it. */
  show: (raw?: string) => void
  /** Change the value of an open dialog in place (no new history entry). */
  replace: (raw: string) => void
}

/**
 * Drive a dialog from the `?<name>` URL parameter.
 *
 * Args:
 *   name: The query parameter.
 *   parse: Its value ('' when bare) to the dialog's, or null when it isn't valid.
 */
export function useQueryDialog<T>(name: string, parse: (raw: string) => T | null): QueryDialog<T> {
  const route = useRoute()
  const router = useRouter()

  const value = computed<T | null>(() => {
    if (!(name in route.query)) return null
    const raw = route.query[name]
    // a bare `?about` comes through as null
    return parse(typeof raw === 'string' ? raw : '')
  })

  /** Whether this page added the parameter (so closing goes back), rather than the page loading with it. */
  let pushed = false
  // Back (or forward) out of the dialog: the history entry this page pushed is gone.
  watch(value, (current) => {
    if (current === null) pushed = false
  })

  /** A query value: '' stays a bare `?<name>`. */
  const queryValue = (raw: string) => raw || null

  const open = computed({
    get: () => value.value !== null,
    set: (isOpen: boolean) => {
      if (isOpen || value.value === null) return
      if (pushed) router.back()
      else void router.replace({ query: { ...route.query, [name]: undefined } })
      pushed = false
    },
  })

  return {
    value,
    open,
    show: (raw = '') => {
      pushed = true
      void router.push({ query: { ...route.query, [name]: queryValue(raw) } })
    },
    replace: (raw) => void router.replace({ query: { ...route.query, [name]: queryValue(raw) } }),
  }
}
