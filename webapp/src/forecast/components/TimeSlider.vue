<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'

/**
 * The forecast's timeline as a thin bar along the controls panel: where playback is, how far the run reaches
 * (a tick at each local midnight, a line at now) and which frames have loaded. Drag or click it to pick a frame,
 * or use the arrow keys while it has focus. Positions follow time, not frame number, so a run that goes from
 * hourly to 3-hourly frames still reads as a time axis.
 */
const props = defineProps<{
  /** The frames' forecast hours, ascending. */
  hours: number[]
  /** The run's initialization time (ISO 8601). */
  initialized: string
  /** Whether each frame's tiles have loaded. */
  loaded: boolean[]
}>()

const index = defineModel<number>('index', { required: true })

const HOUR_MS = 3_600_000
const labelFormat = new Intl.DateTimeFormat('en-US', {
  weekday: 'short',
  hour: 'numeric',
})

const start = computed(() => new Date(props.initialized).getTime())
const first = computed(() => props.hours[0] ?? 0)
const span = computed(() => Math.max((props.hours.at(-1) ?? 0) - first.value, 1))

/** Fraction along the bar of a forecast hour. */
function at(hour: number): number {
  return (hour - first.value) / span.value
}

function percent(fraction: number): string {
  return `${(fraction * 100).toFixed(3)}%`
}

/** Local midnights inside the run, as fractions along the bar. */
const midnights = computed(() => {
  const end = start.value + (first.value + span.value) * HOUR_MS
  const day = new Date(start.value + first.value * HOUR_MS)
  const ticks: number[] = []
  for (day.setHours(24, 0, 0, 0); day.getTime() < end; day.setDate(day.getDate() + 1)) {
    ticks.push(at((day.getTime() - start.value) / HOUR_MS))
  }
  return ticks
})

// Now, kept current to the minute.
const now = ref(Date.now())
const clock = setInterval(() => (now.value = Date.now()), 60_000)
onBeforeUnmount(() => clearInterval(clock))
const nowAt = computed(() => {
  const fraction = at((now.value - start.value) / HOUR_MS)
  return fraction > 0 && fraction < 1 ? fraction : null
})

/** Runs of loaded frames, as `[from, to]` fractions: each frame counts from its own time to the next frame's. */
const loadedSpans = computed(() => {
  const spans: [number, number][] = []
  props.hours.forEach((hour, i) => {
    if (!props.loaded[i]) return
    const from = at(hour)
    const to = i + 1 < props.hours.length ? at(props.hours[i + 1]) : 1
    const last = spans.at(-1)
    if (last && last[1] === from) last[1] = to
    else spans.push([from, to])
  })
  return spans
})

const current = computed(() => at(props.hours[index.value] ?? first.value))

function label(i: number): string {
  const hour = props.hours[i]
  return hour === undefined ? '' : `${labelFormat.format(new Date(start.value + hour * HOUR_MS))} · +${hour}h`
}

// --- pointer: pick the frame nearest the pointer's time

const track = ref<HTMLElement>()
/** The frame under the hovering pointer, for its time label. */
const hovered = ref<number | null>(null)
const dragging = ref(false)

function nearest(event: PointerEvent): number {
  const rect = track.value?.getBoundingClientRect()
  if (!rect || !props.hours.length) return 0
  const hour = first.value + Math.min(Math.max((event.clientX - rect.left) / rect.width, 0), 1) * span.value
  let best = 0
  props.hours.forEach((h, i) => {
    if (Math.abs(h - hour) < Math.abs(props.hours[best] - hour)) best = i
  })
  return best
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0) return
  ;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
  dragging.value = true
  index.value = nearest(event)
}

function onPointerMove(event: PointerEvent) {
  const i = nearest(event)
  hovered.value = event.pointerType === 'mouse' || dragging.value ? i : null
  if (dragging.value) index.value = i
}

function onPointerUp() {
  dragging.value = false
}

function onKeydown(event: KeyboardEvent) {
  const last = props.hours.length - 1
  const moves: Record<string, number> = {
    ArrowLeft: index.value - 1,
    ArrowDown: index.value - 1,
    ArrowRight: index.value + 1,
    ArrowUp: index.value + 1,
    Home: 0,
    End: last,
  }
  if (!(event.key in moves) || last < 0) return
  event.preventDefault()
  event.stopPropagation() // the map's own arrow-key shortcut would step a second time
  index.value = Math.min(Math.max(moves[event.key], 0), last)
}
</script>

<template>
  <div
    class="time-slider"
    :class="{ dragging }"
    role="slider"
    tabindex="0"
    aria-label="Forecast time"
    aria-valuemin="0"
    :aria-valuemax="Math.max(hours.length - 1, 0)"
    :aria-valuenow="index"
    :aria-valuetext="label(index)"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerUp"
    @pointerleave="hovered = null"
    @keydown="onKeydown"
  >
    <div ref="track" class="track">
      <div class="bar">
        <div
          v-for="[from, to] in loadedSpans"
          :key="from"
          class="loaded"
          :style="{ left: percent(from), width: percent(to - from) }"
        ></div>
        <div class="played" :style="{ width: percent(current) }"></div>
        <div v-for="tick in midnights" :key="tick" class="midnight" :style="{ left: percent(tick) }"></div>
        <div v-if="nowAt !== null" class="now" :style="{ left: percent(nowAt) }" title="Now"></div>
      </div>
      <div class="thumb" :style="{ left: percent(current) }"></div>
      <div v-if="hovered !== null" class="hover-label shadow-sm" :style="{ left: percent(at(hours[hovered])) }">
        {{ label(hovered) }}
      </div>
    </div>
  </div>
</template>

<style scoped>
/* A tall, invisible hit area around a thin bar, inset so the thumb stays inside at either end. */
.time-slider {
  padding-inline: 10px;
  cursor: pointer;
  touch-action: none;
  outline: none;
}

.track {
  position: relative;
  height: 14px;
}

.bar {
  position: absolute;
  inset: 5px 0;
  overflow: hidden;
  background: var(--bs-border-color);
  transition: inset 0.12s ease;
}

.time-slider:hover .bar,
.time-slider.dragging .bar,
.time-slider:focus-visible .bar {
  inset: 4px 0;
}

/* frames whose tiles are ready, like a video's buffered range */
.loaded {
  position: absolute;
  top: 0;
  bottom: 0;
  background: var(--bs-secondary-color);
  opacity: 0.45;
}

.played {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  background: var(--up-accent);
}

.midnight {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 2px;
  margin-left: -1px;
  background: var(--bs-body-bg);
}

.now {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 2px;
  margin-left: -1px;
  background: var(--bs-body-color);
}

.thumb {
  position: absolute;
  top: 50%;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--up-accent);
  box-shadow: 0 0 0 2px var(--bs-body-bg);
  transform: translate(-50%, -50%) scale(0.8);
  transition: transform 0.12s ease;
  pointer-events: none;
}

.time-slider:hover .thumb,
.time-slider.dragging .thumb {
  transform: translate(-50%, -50%) scale(1.2);
}

.time-slider:focus-visible .thumb {
  transform: translate(-50%, -50%) scale(1.2);
  box-shadow:
    0 0 0 2px var(--bs-body-bg),
    0 0 0 0.25rem var(--bs-focus-ring-color);
}

/* Below the bar (and the pointer), clear of the playback buttons and time above it. */
.hover-label {
  position: absolute;
  top: calc(100% + 16px);
  padding: 0.1rem 0.4rem;
  border: 1px solid var(--bs-border-color);
  border-radius: var(--bs-border-radius-sm);
  background: var(--bs-body-bg);
  color: var(--bs-body-color);
  font-size: 0.75rem;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  transform: translateX(-50%);
  pointer-events: none;
}
</style>
