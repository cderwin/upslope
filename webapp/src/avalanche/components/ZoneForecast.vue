<script setup lang="ts">
import { ExternalLink, TriangleAlert } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { DANGER_ICONS, NO_RATING_ICON, ratingLabel, type AvalancheZone, type ZoneDetails } from '@/avalanche/zone'
import { zoneName } from '@/time'

/** An avalanche zone's forecast, at the top of a clicked point's menu: its rating, zone, center and a link to it. */
const props = defineProps<{ zone: AvalancheZone }>()

const TIME_FORMAT = new Intl.DateTimeFormat('en-US', { weekday: 'short', hour: 'numeric', minute: '2-digit' })

function formatTime(time: Date): string {
  return `${TIME_FORMAT.format(time)} ${zoneName(time)}`
}

const rating = computed(() => ratingLabel(props.zone))

/** The zone with the details its source fetches when its popup opens (Avalanche Canada's issue and expiry times). */
const details = ref<ZoneDetails | null>(null)
let abort: AbortController | null = null

watch(
  () => props.zone,
  (zone) => {
    abort?.abort()
    details.value = null
    if (!zone.loadDetails) return
    const controller = (abort = new AbortController())
    zone
      .loadDetails(controller.signal)
      .then((loaded) => !controller.signal.aborted && (details.value = loaded))
      .catch((e) => !controller.signal.aborted && console.error('[avalanche] forecast details', e))
  },
  { immediate: true },
)

onBeforeUnmount(() => abort?.abort())

const shown = computed(() => ({ ...props.zone, ...details.value }))

const icon = computed(() => (props.zone.level ? DANGER_ICONS[props.zone.level] : NO_RATING_ICON))

/** When the rating was issued and expires (or expired); only for a rating, current or expired. */
const times = computed(() => {
  const { issued, expires, status } = shown.value
  if (status === 'expired') return expires ? `Expired ${formatTime(expires)}` : ''
  if (status !== 'rated') return ''
  return [issued && `Issued ${formatTime(issued)}`, expires && `Expires ${formatTime(expires)}`].filter(Boolean).join(' · ')
})
</script>

<template>
  <section class="zone-forecast" :aria-label="`Avalanche forecast for ${zone.name}`">
    <div class="zone-body">
      <div class="d-flex align-items-center gap-2">
        <img :src="icon" alt="" class="danger-icon" />
        <div>
          <div class="overline">Avalanche danger</div>
          <div class="fw-semibold">{{ rating }}</div>
        </div>
      </div>
      <div v-if="zone.warning" class="alert alert-danger d-flex align-items-center gap-1 py-1 px-2 mt-2 mb-0 fw-semibold">
        <TriangleAlert :size="14" aria-hidden="true" />
        Avalanche warning
      </div>
      <div class="fw-semibold mt-2">{{ zone.name }}</div>
      <div class="text-body-secondary">
        <a v-if="shown.centerUrl" :href="shown.centerUrl" target="_blank" rel="noopener">{{ zone.center }}</a>
        <template v-else>{{ zone.center }}</template>
      </div>
      <div v-if="times" class="meta tnum mt-2">{{ times }}</div>
    </div>
    <a
      v-if="zone.url"
      :href="zone.url"
      target="_blank"
      rel="noopener"
      class="dropdown-item d-flex align-items-center gap-2"
      role="menuitem"
    >
      <ExternalLink :size="16" aria-hidden="true" />
      {{ zone.status === 'rated' || zone.status === 'expired' ? 'Full forecast' : 'Avalanche information' }}
    </a>
  </section>
</template>

<style scoped>
.zone-forecast {
  width: 18rem;
  max-width: calc(100vw - 20px);
  padding-bottom: 0.25rem;
  margin-bottom: 0.25rem;
  border-bottom: var(--bs-border-width) solid var(--bs-border-color-translucent);
}

.zone-body {
  padding: 0.6rem 0.75rem 0.4rem;
}

/* The scale's icons differ in width (a diamond, with one to three tilted squares beside it); same height. */
.danger-icon {
  height: 32px;
  width: auto;
  flex-shrink: 0;
}

.meta {
  font-size: 12px;
  color: var(--up-muted);
}
</style>
