<script setup lang="ts">
import { ExternalLink, TriangleAlert } from '@lucide/vue'
import { computed } from 'vue'
import { DANGER_ICONS, DANGER_LABELS, NO_RATING_ICON, type AvalancheZone } from '@/avalanche/api'
import { zoneName } from '@/time'

/** An avalanche zone's forecast, at the top of a clicked point's menu: its rating, zone, center and a link to it. */
const props = defineProps<{ zone: AvalancheZone }>()

const TIME_FORMAT = new Intl.DateTimeFormat('en-US', { weekday: 'short', hour: 'numeric', minute: '2-digit' })

function formatTime(time: Date): string {
  return `${TIME_FORMAT.format(time)} ${zoneName(time)}`
}

const rating = computed(() => {
  const { level, status } = props.zone
  if (level) return `${level} – ${DANGER_LABELS[level]}`
  if (status === 'expired') return 'Rating expired'
  if (status === 'off-season') return 'Off season'
  return 'No rating'
})

const icon = computed(() => (props.zone.level ? DANGER_ICONS[props.zone.level] : NO_RATING_ICON))

/** When the rating was issued and expires (or expired); only for a rating, current or expired. */
const times = computed(() => {
  const { issued, expires, status } = props.zone
  if (status === 'expired') return expires ? `Expired ${formatTime(expires)}` : ''
  if (status !== 'rated') return ''
  return [issued && `Issued ${formatTime(issued)}`, expires && `Expires ${formatTime(expires)}`].filter(Boolean).join(' · ')
})

/** An expired or out-of-season forecast's advice is out of date. */
const advice = computed(() =>
  props.zone.status === 'rated' || props.zone.status === 'no-rating' ? props.zone.travelAdvice : null,
)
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
        <a v-if="zone.centerUrl" :href="zone.centerUrl" target="_blank" rel="noopener">{{ zone.center }}</a>
        <template v-else>{{ zone.center }}</template>
      </div>
      <p v-if="advice" class="advice mt-2 mb-0">{{ advice }}</p>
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

.advice {
  white-space: normal;
}

.meta {
  font-size: 12px;
  color: var(--up-muted);
}
</style>
