import type { Units } from '@/settings/settings'
import { displayUnit, formatHeight, type DisplayUnit } from '@/pointForecast/units'
import type { ObservedVariable, Sensor, SensorSummary, Station, Timeseries } from './types'

/**
 * How the stations dialog lays out observations: display units per variable, the hourly table's grouped columns
 * (like variables side by side, as NWAC's tables have them) and the values each cell shows.
 */

const same = (value: number) => value

/** Snow is shown in inches or centimetres, not the feet or metres other heights are. */
const SNOW_DEPTH: Record<Units, DisplayUnit> = {
  imperial: { label: 'in', decimals: 0, convert: (m) => m / 0.0254 },
  metric: { label: 'cm', decimals: 0, convert: (m) => m * 100 },
}
const NEW_SNOW: Record<Units, DisplayUnit> = {
  imperial: { label: 'in', decimals: 1, convert: (m) => m / 0.0254 },
  metric: { label: 'cm', decimals: 0, convert: (m) => m * 100 },
}
const SWE: Record<Units, DisplayUnit> = {
  imperial: { label: 'in', decimals: 1, convert: (mm) => mm / 25.4 },
  metric: { label: 'mm', decimals: 0, convert: same },
}

const VARIABLE_UNITS: Record<string, Record<Units, DisplayUnit>> = {
  snow_depth: SNOW_DEPTH,
  new_snow_24h: NEW_SNOW,
  snow_water_equivalent: SWE,
}

/** How to show a variable's values (the server sends `units`). */
export function variableUnit(variable: string, units: string, system: Units): DisplayUnit {
  return VARIABLE_UNITS[variable]?.[system] ?? displayUnit(units, system)
}

/** A value in display units, without its label; `—` for none. */
export function formatValue(value: number | null | undefined, unit: DisplayUnit, signed = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const converted = unit.convert(value)
  const shown = converted.toLocaleString('en-US', {
    minimumFractionDigits: unit.decimals,
    maximumFractionDigits: unit.decimals,
  })
  // -0 after rounding reads as a change that wasn't
  if (/^-0(\.0+)?$/.test(shown)) return shown.slice(1)
  return signed && converted > 0 && !/^0(\.0+)?$/.test(shown) ? `+${shown}` : shown
}

const COMPASS = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW']

/** `SW` for 225°. */
export function compass(degrees: number | null | undefined): string {
  if (degrees === null || degrees === undefined || !Number.isFinite(degrees)) return '—'
  return COMPASS[Math.round((((degrees % 360) + 360) % 360) / 22.5) % 16]
}

/** What a column shows of its sensor. */
export type ColumnValue = 'value' | 'sum24' | 'change24'

export interface Column {
  key: string
  sensor: Sensor
  value: ColumnValue
  /** Its header under the group's, e.g. `Gust`. */
  label: string
  /** In a view: which station, e.g. `Summit · 6,830 ft`. */
  where: string | null
  unit: DisplayUnit
}

export interface ColumnGroup {
  name: string
  /** The group's display unit, e.g. `°F`; '' when its columns differ. */
  unit: string
  columns: Column[]
}

/** The table's groups, in order: each lists its variables and what to show of each. */
const FAMILIES: { name: string; parts: { variable: string; value: ColumnValue; label: string }[] }[] = [
  { name: 'Temp', parts: [{ variable: 'air_temperature', value: 'value', label: 'Temp' }] },
  { name: 'RH', parts: [{ variable: 'relative_humidity', value: 'value', label: 'RH' }] },
  {
    name: 'Wind',
    parts: [
      { variable: 'wind_speed', value: 'value', label: 'Speed' },
      { variable: 'wind_gust', value: 'value', label: 'Gust' },
      { variable: 'wind_direction', value: 'value', label: 'Dir' },
    ],
  },
  {
    name: 'Precip',
    parts: [
      { variable: 'precipitation', value: 'value', label: '1 h' },
      { variable: 'precipitation', value: 'sum24', label: '24 h' },
    ],
  },
  {
    name: 'Snow',
    parts: [
      { variable: 'snow_depth', value: 'value', label: 'Depth' },
      { variable: 'snow_depth', value: 'change24', label: '24 h Δ' },
      { variable: 'new_snow_24h', value: 'value', label: '24 h new' },
    ],
  },
  {
    name: 'SWE',
    parts: [
      { variable: 'snow_water_equivalent', value: 'value', label: 'SWE' },
      { variable: 'snow_water_equivalent', value: 'change24', label: '24 h Δ' },
    ],
  },
  { name: 'Solar', parts: [{ variable: 'shortwave_radiation', value: 'value', label: 'Solar' }] },
  { name: 'Pressure', parts: [{ variable: 'pressure', value: 'value', label: 'Pressure' }] },
]

function where(sensor: Sensor, system: Units): string | null {
  if (!sensor.label) return null
  return sensor.elevation_m === null ? sensor.label : `${sensor.label} · ${formatHeight(sensor.elevation_m, system)}`
}

/**
 * A station's (or view's) table columns, grouped. In a view, a group has a column per station that has it, each
 * station's columns together (Summit's speed, gust and direction, then Base's).
 */
export function tableColumns(station: Station, variables: ObservedVariable[], system: Units): ColumnGroup[] {
  const known = new Set(FAMILIES.flatMap((family) => family.parts.map((part) => part.variable)))
  const families = [
    ...FAMILIES,
    // anything the table doesn't know yet gets a column of its own
    ...variables
      .filter((variable) => !known.has(variable.id))
      .map((variable) => ({ name: variable.name, parts: [{ variable: variable.id, value: 'value' as ColumnValue, label: variable.name }] })),
  ]
  const labels = [...new Set(station.sensors.map((sensor) => sensor.label ?? ''))]
  const groups: ColumnGroup[] = []
  for (const family of families) {
    const columns: Column[] = []
    for (const label of labels) {
      for (const part of family.parts) {
        const sensor = station.sensors.find((s) => s.variable === part.variable && (s.label ?? '') === label)
        if (!sensor) continue
        columns.push({
          key: `${sensor.id}:${part.value}`,
          sensor,
          value: part.value,
          label: part.label,
          where: where(sensor, system),
          unit: variableUnit(sensor.variable, sensor.units, system),
        })
      }
    }
    if (!columns.length) continue
    const units = new Set(columns.filter((c) => c.sensor.variable !== 'wind_direction').map((c) => c.unit.label))
    groups.push({ name: family.name, unit: units.size === 1 ? [...units][0] : '', columns })
  }
  return groups
}

export interface Cell {
  value: number | null
  /** Why it looks wrong, if it does. */
  flag: string | null
  /** A 24-hour sum missing some hours: how many it has. */
  hours?: number
}

/** Hours a 24-hour sum needs to be whole. */
export const DAY_HOURS = 24

/** A 24-hour summary's total that's missing hours: how many it has (undefined when whole, or there's none). */
export function partialHours(summary: SensorSummary | undefined): number | undefined {
  if (summary?.total === undefined) return undefined
  const hours = summary.count ?? 0
  return hours < DAY_HOURS ? hours : undefined
}

/** Each column's value at each time (the series' order, oldest first). */
export function columnValues(column: Column, series: Timeseries): Cell[] {
  const values = series.series[column.sensor.id] ?? []
  const flags = series.flags[column.sensor.id] ?? {}
  const flag = (i: number) => flags[String(i)] ?? null
  if (column.value === 'sum24') {
    // the 24 hours ending at each hour; none until a full day has been loaded
    return values.map((_, i) => {
      if (i < 23) return { value: null, flag: null }
      // hours missing or flagged leave a partial sum: still shown, but marked
      let total: number | null = null
      let hours = 0
      for (let j = i - 23; j <= i; j++) {
        const value = values[j]
        if (value !== null && flag(j) === null) {
          total = (total ?? 0) + value
          hours++
        }
      }
      return total !== null && hours < DAY_HOURS ? { value: total, flag: null, hours } : { value: total, flag: null }
    })
  }
  if (column.value === 'change24') {
    return values.map((value, i) => {
      const before = i >= 24 ? values[i - 24] : null
      const usable = value !== null && before !== null && flag(i) === null && flag(i - 24) === null
      return { value: usable ? value - (before as number) : null, flag: null }
    })
  }
  return values.map((value, i) => ({ value, flag: flag(i) }))
}

/** The first of a station's sensors that measures `variable` (a view may have several). */
export function firstSensor(station: Station, variable: string): Sensor | null {
  return station.sensors.find((sensor) => sensor.variable === variable) ?? null
}
