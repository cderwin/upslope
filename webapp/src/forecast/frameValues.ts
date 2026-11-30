import type { Legend } from './types'

/** e.g. `31 °F` or `0.25 in`, with the legend's decimal places. */
export function formatValue(value: number, legend: Pick<Legend, 'units' | 'decimals'> | null): string {
  const decimals = legend?.decimals ?? 1
  // avoid "-0" for values that round to zero
  const text = (Math.abs(value) < 0.5 * 10 ** -decimals ? 0 : value).toFixed(decimals)
  return legend?.units ? `${text} ${legend.units}` : text
}
