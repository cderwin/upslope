<script setup lang="ts">
import { EllipsisVertical, Maximize2, Minimize2, Minus, Plus } from '@lucide/vue'
import { computed } from 'vue'
import { runLabel as formatRun } from '@/forecast/api'
import type { ModelChoice, Selection } from '@/forecast/selection'
import type { ForecastLayer } from '@/forecast/types'
import PlaybackButtons from './PlaybackButtons.vue'
import TimeSlider from './TimeSlider.vue'
import { setControlsCollapsed, settings } from '@/settings/settings'
import { TIME_ZONE } from '@/time'

/**
 * The map's panel: playback, the valid time and the timeline on top (the same collapsed or not), then the model
 * and opacity. The layer itself is picked on the layer rail. The avalanche layer has no model or time steps: its
 * panel is a title, when its forecasts were fetched, and opacity.
 */
const props = defineProps<{
  /** Set on the avalanche layer, with when its forecasts were last fetched (null while they load). */
  avalanche?: { updated: Date | null } | null
  models: ModelChoice[]
  selection: Selection
  layer: ForecastLayer
  hours: number[]
  /** Whether each frame's tiles have loaded. */
  loaded: boolean[]
  /** 0–1 */
  opacity: number
}>()

const emit = defineEmits<{
  selectModel: [id: string]
  /** Move along the timeline by this many frames. */
  step: [delta: number]
  /** Raise (+1) or lower (-1) the overlay's opacity by one step. */
  stepOpacity: [delta: 1 | -1]
}>()

/** e.g. `HRRR 3km · Nov 9 12Z`, or `HRRR 3km · no run` for a model without the run being shown. */
function modelLabel(model: ModelChoice): string {
  return `${model.name} · ${model.initialized ? formatRun(model.initialized) : 'no run'}`
}

const index = defineModel<number>('index', { required: true })
const playing = defineModel<boolean>('playing', { required: true })

// In the viewer's time zone (src/time.ts), which the label names.
const validFormat = new Intl.DateTimeFormat('en-US', {
  weekday: 'short',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  timeZoneName: 'short',
})

const initialized = computed(() => new Date(props.layer.initialized))

const offsetLabel = computed(() => {
  const hour = props.hours[index.value]
  return hour === undefined ? '' : `+${String(hour).padStart(2, '0')}h`
})

const validLabel = computed(() => {
  const hour = props.hours[index.value]
  const start = initialized.value.getTime()
  if (hour === undefined || Number.isNaN(start)) return offsetLabel.value || '—'
  return validFormat.format(new Date(start + hour * 3_600_000))
})

const UPDATED_FORMAT = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })

const toggleLabel = computed(() => (settings.controlsCollapsed ? 'Show the controls' : 'Hide the controls'))
</script>

<template>
  <div class="map-controls card shadow-sm" :class="{ collapsed: settings.controlsCollapsed }">
    <div class="card-body vstack gap-2">
      <!-- The top row and the timeline are the same collapsed or not, so neither moves when the panel toggles. -->
      <div class="d-flex align-items-center gap-2">
        <button
          type="button"
          class="btn btn-sm btn-link text-body-secondary border icon-button corner-button"
          :title="toggleLabel"
          :aria-label="toggleLabel"
          @click="setControlsCollapsed(!settings.controlsCollapsed)"
        >
          <component :is="settings.controlsCollapsed ? Maximize2 : Minimize2" :size="14" aria-hidden="true" />
        </button>
        <span v-if="avalanche" class="small min-width-0 lh-sm">
          <span class="fw-semibold">Avalanche danger</span>
          <span v-if="avalanche.updated" class="text-body-secondary text-nowrap ms-1">
            updated {{ UPDATED_FORMAT.format(avalanche.updated) }}
          </span>
        </span>
        <PlaybackButtons v-if="!avalanche" v-model:playing="playing" @step="(delta) => emit('step', delta)" />
        <span v-if="!avalanche" class="small min-width-0 lh-sm">
          <span class="fw-semibold" :title="`Times are in your time zone (${TIME_ZONE})`">{{ validLabel }}</span>
          <span v-if="offsetLabel" class="text-body-secondary tnum text-nowrap ms-1">{{ offsetLabel }}</span>
          <!-- The run is in the model picker's label; only a run other than the latest needs calling out. -->
          <span v-if="!layer.latest" class="badge text-bg-warning ms-1">not the latest</span>
        </span>
      </div>

      <!-- Collapsed, it's the panel's bottom edge. -->
      <TimeSlider
        v-if="!avalanche"
        v-model:index="index"
        class="full-bleed"
        :class="{ 'bottom-edge': settings.controlsCollapsed }"
        :hours="hours"
        :initialized="layer.initialized"
        :loaded="loaded"
      />

      <template v-if="!settings.controlsCollapsed">
        <div v-if="!avalanche" class="d-flex align-items-center gap-1">
          <select
            class="form-select form-select-sm min-width-0"
            aria-label="Model"
            :value="selection.model"
            @change="emit('selectModel', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="model in models" :key="model.id" :value="model.id" :disabled="model.disabled">
              {{ modelLabel(model) }}
            </option>
          </select>
          <div v-if="$slots.menu" class="dropdown">
            <button
              type="button"
              class="btn btn-sm btn-link text-body-secondary border icon-button corner-button"
              data-bs-toggle="dropdown"
              aria-expanded="false"
              title="More actions"
              aria-label="More actions"
            >
              <EllipsisVertical :size="16" aria-hidden="true" />
            </button>
            <ul class="dropdown-menu dropdown-menu-end small-menu">
              <slot name="menu" />
            </ul>
          </div>
        </div>

        <!-- Buttons, not a slider, so it can't be mistaken for the timeline. -->
        <div class="d-flex align-items-center gap-1 small">
          <span class="text-body-secondary">Opacity</span>
          <button
            type="button"
            class="btn btn-sm btn-outline-secondary icon-button step-button ms-auto"
            title="Less opaque ([)"
            aria-label="Less opaque"
            :disabled="opacity <= 0"
            @click="emit('stepOpacity', -1)"
          >
            <Minus :size="14" aria-hidden="true" />
          </button>
          <span class="opacity-value text-center" aria-live="polite">{{ Math.round(opacity * 100) }}%</span>
          <button
            type="button"
            class="btn btn-sm btn-outline-secondary icon-button step-button"
            title="More opaque (])"
            aria-label="More opaque"
            :disabled="opacity >= 1"
            @click="emit('stepOpacity', 1)"
          >
            <Plus :size="14" aria-hidden="true" />
          </button>
        </div>

        <slot />
      </template>
    </div>
  </div>
</template>

<style scoped>
/* The same width collapsed or not, so the top row and the timeline stay put. */
.map-controls {
  position: absolute;
  top: 10px;
  left: 10px;
  z-index: 1;
  width: min(320px, calc(100% - 20px));
}

/* Flex items default to their content's width; let the select shrink in a narrow panel. */
.min-width-0 {
  min-width: 0;
}

/* Edge to edge of the card, through the body's padding. */
.full-bleed {
  margin-inline: calc(-1 * var(--bs-card-spacer-x));
}

/* Collapsed, the timeline sits on the card's bottom edge. */
.bottom-edge {
  margin-bottom: calc(-1 * var(--bs-card-spacer-y) + 2px);
}

/* On phones, dock at the bottom, above the map's attribution and beside its zoom buttons. */
@media (max-width: 575.98px) {
  .map-controls {
    top: auto;
    bottom: 36px;
    width: auto;
    right: 50px;
  }
}

/* Center the icon in the button; an inline SVG otherwise sits on the text baseline. */
.icon-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  padding: 0;
}

.step-button {
  width: 1.75rem;
  height: 1.5rem;
}

.opacity-value {
  min-width: 2.75rem;
}

/* Collapse/expand (top left) and the ⋮ menu (top right): squares as tall as the small selects beside it
   (Bootstrap's .form-select-sm and .btn-sm height, at the same 0.875rem font size). */
.corner-button {
  --size: calc(1.5em + 0.5rem + 2 * var(--bs-border-width));
  font-size: 0.875rem;
  width: var(--size);
  height: var(--size);
}

/* The ⋮ menu holds a few short actions; Bootstrap's default menu is roomy for that. */
.small-menu {
  --bs-dropdown-min-width: 0;
  --bs-dropdown-font-size: 0.8125rem;
  --bs-dropdown-padding-y: 0.25rem;
  --bs-dropdown-item-padding-x: 0.75rem;
  --bs-dropdown-item-padding-y: 0.2rem;
}
</style>
