/**
 * Times are shown in the viewer's own time zone: the forecast area spans Pacific, Mountain and Alaska time, so no
 * one zone suits everyone. Wherever a time appears, its zone is named with it.
 */

/** The viewer's time zone, e.g. `America/Denver`. */
export const TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone

const SHORT_ZONE = new Intl.DateTimeFormat('en-US', { timeZoneName: 'short' })

/** The zone's short name at a time, e.g. `MST` (or `GMT-7` where the browser has none). */
export function zoneName(at: Date = new Date()): string {
  return SHORT_ZONE.formatToParts(at).find((part) => part.type === 'timeZoneName')?.value ?? TIME_ZONE
}
