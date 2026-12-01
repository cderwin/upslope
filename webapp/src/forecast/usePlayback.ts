import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import { ready } from './tiles'
import type { ForecastLayer } from './types'

/**
 * Frame selection and looping playback for one forecast layer.
 *
 * The map prefetches every frame's tiles in view (see `tiles.ts`); playback skips frames whose tiles aren't
 * there yet rather than stalling on them.
 */
export function usePlayback(layer: Ref<ForecastLayer | undefined>, intervalMs: Readonly<Ref<number>>) {
  const index = ref(0)
  const playing = ref(false)

  const frames = computed(() => layer.value?.frames ?? [])
  const frame = computed(() => frames.value[index.value])
  /** Whether each frame's tiles are ready. */
  const loaded = computed(() => frames.value.map((f) => ready.has(f.url)))
  const loadProgress = computed(() =>
    loaded.value.length ? loaded.value.filter(Boolean).length / loaded.value.length : 1,
  )

  /** Select the frame whose hour is closest to `hour`. */
  function seekHour(hour: number) {
    let best = 0
    frames.value.forEach((f, i) => {
      if (Math.abs(f.hour - hour) < Math.abs(frames.value[best].hour - hour)) best = i
    })
    index.value = best
  }

  function step(delta: number) {
    const count = frames.value.length
    if (count) index.value = (index.value + delta + count) % count
  }

  /** Advance to the next frame whose tiles are ready, if any is. */
  function advance() {
    const count = frames.value.length
    for (let offset = 1; offset <= count; offset++) {
      const next = (index.value + offset) % count
      if (ready.has(frames.value[next].url)) {
        index.value = next
        return
      }
    }
  }

  let timer: ReturnType<typeof setInterval> | undefined
  // Restart the timer when the speed changes mid-playback.
  watch([playing, intervalMs], ([isPlaying, ms]) => {
    clearInterval(timer)
    if (isPlaying) timer = setInterval(advance, ms)
  })
  onScopeDispose(() => clearInterval(timer))

  return { index, frames, frame, playing, loaded, loadProgress, seekHour, step }
}
