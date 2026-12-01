<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, type RouteLocationRaw } from 'vue-router'
import { useBootstrapModal } from '@/annotation/useBootstrapModal'
import { ago, runLabel, runParam } from '@/forecast/api'
import { forecastStatus, refreshStatus } from '@/forecast/status'
import type { ModelStatus, ModelSyncStatus } from '@/forecast/types'

/** Each model's latest run and what the sync's last check did for it. Opened from the map's menu (Forecast status). */
const open = defineModel<boolean>('open', { required: true })

const element = ref<HTMLElement | null>(null)
useBootstrapModal(element, open, () => (open.value = false))

const route = useRoute()
const status = computed(() => forecastStatus.status)
const sync = computed(() => status.value?.sync ?? null)
const error = computed(() => forecastStatus.error)
const now = ref(Date.now())
let timer: number | undefined

/** Models whose section is open; every section starts collapsed each time the dialog opens. */
const expanded = ref(new Set<string>())

function toggle(model: string) {
  const next = new Set(expanded.value)
  if (!next.delete(model)) next.add(model)
  expanded.value = next
}

watch(
  open,
  (isOpen) => {
    window.clearInterval(timer)
    if (!isOpen) return
    expanded.value = new Set()
    now.value = Date.now()
    void refreshStatus()
    // the app refreshes the status every minute; this keeps the "… ago" times current
    timer = window.setInterval(() => (now.value = Date.now()), 30_000)
  },
  { immediate: true },
)
onBeforeUnmount(() => window.clearInterval(timer))

/** A link to the map showing `run` (`undefined` for the latest): this view of it on the map page, else the map. */
function runLink(run: string | undefined): RouteLocationRaw {
  const onMap = route.name === 'map' || route.name === 'map-layer'
  return onMap ? { query: { ...route.query, run } } : { name: 'map', query: { run } }
}

/** What the sync's last check did for a model. */
function lastCheck(model: ModelStatus): ModelSyncStatus | undefined {
  return sync.value?.models.find((each) => each.id === model.id)
}

/** The badge in a collapsed section's header. */
function summary(model: ModelStatus): { label: string; badge: string } {
  const checked = lastCheck(model)
  if (checked?.state === 'failed') return { label: 'failed', badge: 'text-bg-danger' }
  if (checked?.state === 'skipped') return { label: 'skipped', badge: 'text-bg-warning' }
  if (model.latest) return { label: 'up to date', badge: 'text-bg-success' }
  return { label: 'no runs', badge: 'text-bg-secondary' }
}

function close() {
  open.value = false
}
</script>

<template>
  <div ref="element" class="modal fade" tabindex="-1" aria-labelledby="run-status-title">
    <div class="modal-dialog modal-lg modal-dialog-scrollable">
      <div class="modal-content">
        <div class="modal-header">
          <h5 id="run-status-title" class="modal-title">Model runs</h5>
          <button type="button" class="btn-close" aria-label="Close" @click="close"></button>
        </div>
        <div class="modal-body vstack gap-3">
          <div v-if="error" class="alert alert-danger py-2 mb-0 small">{{ error }}</div>
          <div v-if="!status" class="text-body-secondary">Loading…</div>
          <div v-else-if="status.sync_overdue" class="alert alert-warning py-2 mb-0 small">
            The sync hasn't checked for new runs when it should have: it may be stuck or down.
          </div>
          <div v-else-if="sync?.error" class="alert alert-danger py-2 mb-0 small">{{ sync.error }}</div>
          <p v-if="sync" class="small text-body-secondary mb-0">
            <template v-if="sync.state === 'running'">Checking for new runs now (started {{ ago(sync.started_at, now) }}).</template>
            <template v-else>Last checked for new runs {{ ago(sync.finished_at, now) }}.</template>
            Complete runs are archived for point forecasts and drawn on the map.
          </p>

          <section v-for="model in status?.models ?? []" :key="model.id">
            <button
              type="button"
              class="model-toggle btn btn-link text-reset text-decoration-none p-0 w-100 d-flex align-items-center gap-2"
              :aria-expanded="expanded.has(model.id)"
              :aria-controls="`run-status-${model.id}`"
              @click="toggle(model.id)"
            >
              <ChevronRight class="chevron" :class="{ open: expanded.has(model.id) }" :size="14" aria-hidden="true" />
              <!-- On a phone the latest run drops under the name, rather than either breaking mid-phrase. -->
              <span class="d-flex flex-wrap align-items-baseline column-gap-2 text-start">
                <span class="h6 mb-0 text-nowrap">{{ model.name }}</span>
                <span class="small text-body-secondary text-nowrap">
                  {{ model.latest ? `latest ${runLabel(model.latest.initialized)}` : '' }}
                </span>
              </span>
              <span class="badge ms-auto flex-shrink-0" :class="summary(model).badge">{{ summary(model).label }}</span>
            </button>
            <div v-if="expanded.has(model.id)" :id="`run-status-${model.id}`" class="mt-2">
              <dl class="row small mb-0">
                <dt class="col-sm-3 fw-normal text-body-secondary">Latest run</dt>
                <dd class="col-sm-9 mb-1">
                  <template v-if="model.latest">
                    {{ runLabel(model.latest.initialized) }}
                    <RouterLink class="ms-2" :to="runLink(undefined)" @click="close">Show</RouterLink>
                  </template>
                  <span v-else class="text-body-secondary">none yet</span>
                </dd>
                <template v-if="lastCheck(model)">
                  <dt class="col-sm-3 fw-normal text-body-secondary">Last check</dt>
                  <dd class="col-sm-9 mb-1">
                    <template v-if="lastCheck(model)!.archived.length">
                      archived {{ lastCheck(model)!.archived.join(', ') }}
                    </template>
                    <template v-if="lastCheck(model)!.drawn">
                      · drew {{ lastCheck(model)!.drawn }} ({{ lastCheck(model)!.frames }} frames)
                    </template>
                    <span v-if="!lastCheck(model)!.archived.length && !lastCheck(model)!.drawn" class="text-body-secondary">
                      nothing new
                    </span>
                    <div v-if="lastCheck(model)!.error" class="text-danger">{{ lastCheck(model)!.error }}</div>
                    <div v-for="warning in lastCheck(model)!.warnings" :key="warning" class="text-body-secondary">
                      {{ warning }}
                    </div>
                  </dd>
                </template>
                <dt class="col-sm-3 fw-normal text-body-secondary">Kept runs</dt>
                <dd class="col-sm-9 mb-1">
                  <template v-for="(run, i) in model.runs" :key="run.path">
                    <span v-if="i">, </span>
                    <RouterLink :to="runLink(runParam(run))" @click="close">
                      {{ runLabel(run.initialized) }}
                    </RouterLink>
                  </template>
                  <span v-if="!model.runs.length" class="text-body-secondary">none</span>
                </dd>
              </dl>
            </div>
          </section>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.chevron {
  flex-shrink: 0;
  transition: transform 0.15s;
}

.chevron.open {
  transform: rotate(90deg);
}
</style>
