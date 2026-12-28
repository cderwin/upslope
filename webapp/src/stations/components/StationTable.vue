<script setup lang="ts">
import { computed } from 'vue'
import { settings } from '@/settings/settings'
import { columnValues, compass, DAY_HOURS, formatValue, tableColumns, type Cell } from '../display'
import type { ObservedVariable, Station, Timeseries } from '../types'

/**
 * A station's hourly observations, newest first, with like variables grouped (temperature, wind, precipitation,
 * snow…) and, in a view, a column per station that measures each. The header and time column stay put while it
 * scrolls; flagged values are dimmed, with the reason on hover.
 */
const props = defineProps<{
  station: Station
  series: Timeseries
  variables: ObservedVariable[]
  /** A variable whose columns stand out (from the overview's value that opened it). */
  highlight: string | null
  /** Unix seconds: earlier hours are only there for 24-hour changes, and aren't shown. */
  since: number
}>()

const system = computed(() => settings.units)
const groups = computed(() => tableColumns(props.station, props.variables, system.value))
const columns = computed(() => groups.value.flatMap((group) => group.columns))
const cells = computed(() => columns.value.map((column) => columnValues(column, props.series)))
const timezone = computed(() => props.station.timezone ?? 'America/Los_Angeles')

interface Row {
  index: number
  hour: string
  /** The day, on the first row of each day (newest first). */
  day: string | null
}

/** Rows with something measured in them (a station that went quiet has none), newest first, days labelled. */
const shown = computed<Row[]>(() => {
  const hour = new Intl.DateTimeFormat('en-US', { hour: 'numeric', timeZone: timezone.value })
  const day = new Intl.DateTimeFormat('en-US', { weekday: 'short', month: 'short', day: 'numeric', timeZone: timezone.value })
  const measured = (i: number) =>
    cells.value.some((column, c) => columns.value[c].value === 'value' && column[i].value !== null)
  const out: Row[] = []
  let previous = ''
  for (let i = props.series.times.length - 1; i >= 0 && props.series.times[i] >= props.since; i--) {
    if (!measured(i)) continue
    const time = new Date(props.series.times[i] * 1000)
    const date = day.format(time)
    out.push({ index: i, hour: hour.format(time), day: date !== previous ? date : null })
    previous = date
  }
  return out
})

function text(columnIndex: number, cell: Cell): string {
  const column = columns.value[columnIndex]
  if (column.sensor.variable === 'wind_direction') return compass(cell.value)
  return formatValue(cell.value, column.unit, column.value === 'change24')
}

function title(columnIndex: number, cell: Cell): string | undefined {
  const column = columns.value[columnIndex]
  if (cell.flag) return `Flagged (${cell.flag}): outside the plausible range`
  if (cell.hours !== undefined) return `Only ${cell.hours} of the ${DAY_HOURS} hours reported`
  if (column.sensor.variable === 'wind_direction' && cell.value !== null) return `${Math.round(cell.value)}°`
  return undefined
}

function groupStart(columnIndex: number): boolean {
  let start = 0
  for (const group of groups.value) {
    if (columnIndex === start) return true
    start += group.columns.length
  }
  return false
}

const highlighted = (variable: string) => props.highlight === variable

/** Whether any shown 24-hour sum is partial (the table then explains its mark). */
const anyPartial = computed(() =>
  shown.value.some((row) => cells.value.some((column) => column[row.index].hours !== undefined)),
)
</script>

<template>
  <div>
    <div class="table-responsive station-table">
      <table class="table table-sm align-middle mb-0 small">
        <thead>
          <tr>
            <th scope="col" rowspan="2" class="time-col">Time</th>
            <th
              v-for="group in groups"
              :key="group.name"
              scope="colgroup"
              :colspan="group.columns.length"
              class="text-center group"
            >
              {{ group.name }} <span v-if="group.unit" class="unit">{{ group.unit }}</span>
            </th>
          </tr>
          <tr>
            <th
              v-for="(column, i) in columns"
              :key="column.key"
              scope="col"
              class="text-end sub"
              :class="{ 'group-start': groupStart(i), highlight: highlighted(column.sensor.variable) }"
            >
              <span class="d-block">{{ column.label }}</span>
              <span v-if="column.where" class="where d-block">{{ column.where }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in shown" :key="row.index">
            <tr v-if="row.day" class="day">
              <th scope="rowgroup" :colspan="columns.length + 1" class="overline">{{ row.day }}</th>
            </tr>
            <tr>
              <th scope="row" class="time-col tnum">{{ row.hour }}</th>
              <td
                v-for="(column, i) in columns"
                :key="column.key"
                class="text-end tnum"
                :class="{
                  'group-start': groupStart(i),
                  highlight: highlighted(column.sensor.variable),
                  flagged: cells[i][row.index].flag,
                  derived: column.value !== 'value',
                }"
                :title="title(i, cells[i][row.index])"
              >
                {{ text(i, cells[i][row.index])
                }}<span v-if="cells[i][row.index].hours !== undefined" class="partial" aria-hidden="true">*</span>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <p v-if="anyPartial" class="small text-body-secondary mt-1 mb-0">
      <span class="partial">*</span> Fewer than {{ DAY_HOURS }} hours reported: the total covers only those that were.
    </p>
  </div>
</template>

<style scoped>
.station-table {
  max-height: 60vh;
  overflow-y: auto;
}

thead th {
  position: sticky;
  z-index: 2;
  background: var(--bs-modal-bg);
  white-space: nowrap;
  font-weight: 500;
}

thead tr:first-child th {
  top: 0;
}

/* the second header row sits under the first (one line of small text plus padding) */
thead tr:nth-child(2) th {
  top: 1.9rem;
}

.time-col {
  position: sticky;
  left: 0;
  z-index: 1;
  background: var(--bs-modal-bg);
  font-weight: 400;
  white-space: nowrap;
}

thead .time-col {
  z-index: 3;
  vertical-align: bottom;
}

.group {
  border-bottom: 0;
}

.sub {
  vertical-align: bottom;
}

.unit,
.where {
  font-size: 11px;
  font-weight: 400;
  color: var(--up-muted);
}

.group-start {
  border-left: 1px solid var(--up-line);
}

.day th {
  position: sticky;
  left: 0;
  background: var(--bs-modal-bg);
  padding-top: 0.75rem;
}

.highlight {
  background: var(--up-raised);
}

.derived {
  color: var(--up-muted);
}

.partial {
  margin-left: 1px;
  color: var(--up-warning);
}

.flagged {
  color: var(--up-muted);
  text-decoration: line-through;
}
</style>
