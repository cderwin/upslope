<script setup lang="ts">
import { Cloud, CloudRain, Layers, RadioTower, Snowflake, Thermometer, Wind } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'
import AvalancheIcon from '@/components/AvalancheIcon.vue'
import MapButton from '@/components/MapButton.vue'
import type { VariableGroup } from '@/forecast/selection'
import { setGroupLayer, settings } from '@/settings/settings'

/**
 * The map's layers as a column of round buttons down its left edge, one per group (the config's `group`). The
 * group being shown is filled, with its layer's short label beside it. Hovering (or focusing) a group's button
 * opens a tray of its layers beside it; on touch, where there's no hover, tapping the shown group's button
 * opens it. A group's button goes back to the layer last shown from it. Below the groups, apart from them, a toggle
 * draws weather stations over whichever layer is shown.
 */
const props = defineProps<{
  groups: VariableGroup[]
  /** The layer (variable) shown. */
  selected: string
  /** Weather stations are shown. */
  stations: boolean
}>()

const emit = defineEmits<{ select: [id: string]; stations: [shown: boolean] }>()

/** By the config's group names; a group the webapp doesn't know gets a generic icon. */
const ICONS: Record<string, Component> = {
  Temperature: Thermometer,
  Wind,
  Precipitation: CloudRain,
  Snow: Snowflake,
  Clouds: Cloud,
  Avalanche: AvalancheIcon,
}

type Group = VariableGroup

function key(group: Group): string {
  return group.name ?? ''
}

function title(group: Group): string {
  return group.name ?? 'Other'
}

const active = computed(() => props.groups.find((g) => g.variables.some((v) => v.id === props.selected)))

watch(
  () => props.selected,
  (id) => active.value && setGroupLayer(key(active.value), id),
  { immediate: true },
)

/** The layer a group's button shows: the one last shown from it, else its first available one. */
function target(group: Group): string | undefined {
  const available = group.variables.filter((v) => !v.disabled)
  const last = settings.groupLayers[key(group)]
  return (available.find((v) => v.id === last) ?? available[0])?.id
}

// --- the tray: open on hover or focus (or a tap, on touch)

/** The group whose tray is open. */
const open = ref<string | null>(null)
/** The last pointer's type, so a tap (no hover to open the tray) can open it instead. */
let pointer = 'mouse'
let closing: ReturnType<typeof setTimeout> | undefined

function trayLayers(group: Group) {
  if (open.value === key(group)) return group.variables
  return group === active.value ? group.variables.filter((v) => v.id === props.selected) : []
}

function onEnter(group: Group, event: PointerEvent) {
  if (event.pointerType !== 'mouse') return
  clearTimeout(closing)
  open.value = key(group)
}

// After a moment, so the pointer can cross from a button to its tray.
function onLeave(group: Group, event: PointerEvent) {
  if (event.pointerType !== 'mouse') return
  clearTimeout(closing)
  closing = setTimeout(() => open.value === key(group) && (open.value = null), 150)
}

// Only keyboard focus: a click or tap focuses the button too, and the tray then follows the pointer's rules.
function onFocusIn(group: Group, event: FocusEvent) {
  if ((event.target as HTMLElement).matches(':focus-visible')) open.value = key(group)
}

function onFocusOut(group: Group, event: FocusEvent) {
  const item = event.currentTarget as HTMLElement
  if (!item.contains(event.relatedTarget as Node | null) && open.value === key(group)) open.value = null
}

function chooseGroup(group: Group) {
  const touch = pointer !== 'mouse'
  if (group === active.value) {
    if (touch) open.value = open.value === key(group) ? null : key(group)
    return
  }
  const id = target(group)
  if (id) emit('select', id)
  if (touch) open.value = key(group)
}

function chooseLayer(group: Group, id: string) {
  // On touch, the shown layer's label is the way into its group's tray.
  if (pointer !== 'mouse' && open.value !== key(group)) {
    open.value = key(group)
    return
  }
  emit('select', id)
  if (pointer !== 'mouse') open.value = null
}

/** For the number keys: show the nth group, or, if it's shown, its next layer. */
function activate(n: number) {
  const group = props.groups[n]
  if (!group) return
  if (group !== active.value) {
    const id = target(group)
    if (id) emit('select', id)
    return
  }
  const available = group.variables.filter((v) => !v.disabled)
  const at = available.findIndex((v) => v.id === props.selected)
  const next = available[(at + 1) % available.length]
  if (next && next.id !== props.selected) emit('select', next.id)
}

defineExpose({ activate })

// A tap elsewhere, or Escape, closes the tray.
const rail = ref<HTMLElement>()

function onDocumentPointerDown(event: PointerEvent) {
  pointer = event.pointerType
  if (!rail.value?.contains(event.target as Node)) open.value = null
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') open.value = null
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown, true)
  document.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  clearTimeout(closing)
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<template>
  <nav ref="rail" class="layer-rail" aria-label="Map layers">
    <div
      v-for="(group, i) in groups"
      :key="key(group)"
      class="rail-item"
      @pointerenter="onEnter(group, $event)"
      @pointerleave="onLeave(group, $event)"
      @focusin="onFocusIn(group, $event)"
      @focusout="onFocusOut(group, $event)"
    >
      <MapButton
        :label="`${title(group)} (${i + 1})`"
        :active="group === active"
        :disabled="group.variables.every((v) => v.disabled)"
        @click="chooseGroup(group)"
      >
        <component :is="ICONS[key(group)] ?? Layers" aria-hidden="true" />
      </MapButton>
      <TransitionGroup tag="div" name="pill" class="tray" role="group" :aria-label="`${title(group)} layers`">
        <button
          v-for="variable in trayLayers(group)"
          :key="variable.id"
          type="button"
          class="pill"
          :class="{ active: variable.id === selected }"
          :title="variable.name"
          :aria-pressed="variable.id === selected"
          :disabled="variable.disabled"
          @click="chooseLayer(group, variable.id)"
        >
          {{ variable.short || variable.name }}
        </button>
      </TransitionGroup>
    </div>
    <!-- An overlay rather than a layer: it goes over any of them -->
    <div class="rail-item overlay-item">
      <MapButton
        :label="stations ? 'Hide weather stations (S)' : 'Show weather stations (S)'"
        :active="stations"
        @click="emit('stations', !stations)"
      >
        <RadioTower aria-hidden="true" />
      </MapButton>
    </div>
  </nav>
</template>

<style scoped>
/* Below the controls panel at its tallest (expanded), so the rail stays put when the panel toggles; on phones,
   where the panel docks at the bottom, below the legend along the top instead. */
.layer-rail {
  position: absolute;
  top: 196px;
  left: 10px;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
}

.rail-item {
  position: relative;
  display: flex;
  align-items: center;
  pointer-events: auto;
}

/* Set apart from the layer groups: it's drawn over them, not instead of them. */
.overlay-item {
  margin-top: 12px;
}

/* Beside the button; its left padding bridges the gap, so the pointer can cross to it without closing it. */
.tray {
  position: absolute;
  left: 100%;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  width: max-content;
  max-width: calc(100vw - 70px);
  padding-left: 8px;
}

.tray:empty {
  display: none;
}

/* The round buttons' look, as a pill: white in both themes, like the imagery under it. */
.pill {
  height: 28px;
  padding: 0 0.7rem;
  border: none;
  border-radius: 14px;
  background: var(--up-overlay-label-bg);
  color: var(--up-overlay-label-ink);
  box-shadow: 0 2px 8px var(--up-overlay-shadow);
  font-size: 0.8125rem;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
}

.pill.active {
  background: var(--up-accent);
  color: var(--up-on-accent);
}

.pill:disabled {
  cursor: default;
  opacity: 0.55;
}

.pill:focus-visible {
  outline: none;
  box-shadow: 0 0 0 0.25rem var(--bs-focus-ring-color);
}

.pill-enter-active {
  transition:
    opacity 0.12s ease,
    transform 0.12s ease;
}

.pill-enter-from {
  opacity: 0;
  transform: translateX(-6px);
}

/* The rest leave at once, so the shown layer's label doesn't wait on them. */
.pill-leave-active {
  display: none;
}
</style>
