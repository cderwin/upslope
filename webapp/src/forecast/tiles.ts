import maplibregl from 'maplibre-gl'
import { PMTiles, SharedPromiseCache } from 'pmtiles'
import { reactive } from 'vue'
import type { ForecastLayer, LngLat, ValueEncoding } from './types'

/**
 * Forecast frames as tiles: each frame is a PMTiles archive in the public bucket, read a tile at a time with HTTP
 * range requests (python `upslope.sync.tiles`). MapLibre loads them through the `pmtiles://` protocol registered
 * here, and every tile it or the prefetcher fetches goes through one byte cache, so a frame prefetched for playback
 * draws at once when its turn comes.
 *
 * Prefetching follows the viewer: when a layer is shown or the map moves, the tiles in view are fetched for every
 * frame, in playback order from the current one and a few at a time, so the frames shown next arrive first and
 * MapLibre's own requests for the current frame never queue behind hundreds of others. A frame is `ready` once its
 * tiles in view are cached; playback skips frames that aren't.
 */

const PROTOCOL = 'pmtiles'
export const TILE_SIZE = 512
// Tiles cached at once (~5-60 KB each): a layer's whole loop at the current view, and a little more
const TILE_CACHE_SIZE = 3000
// Prefetch requests at once; MapLibre's own come on top of these
const PREFETCH_CONCURRENCY = 6
// Archives whose header and directory are kept (each a few KB)
const ARCHIVE_CACHE_SIZE = 400
// Value tiles kept decoded, for the readout under the cursor
const VALUE_TILE_CACHE_SIZE = 64

const directories = new SharedPromiseCache(ARCHIVE_CACHE_SIZE)
const archives = new Map<string, PMTiles>()
const tiles = new Map<string, Promise<ArrayBuffer | null>>()

function archive(url: string): PMTiles {
  let found = archives.get(url)
  if (!found) {
    found = new PMTiles(url, directories)
    archives.set(url, found)
    if (archives.size > ARCHIVE_CACHE_SIZE) archives.delete(archives.keys().next().value!)
  }
  return found
}

/** One tile of an archive (null where it has none), from the cache or the bucket. */
function tile(url: string, z: number, x: number, y: number): Promise<ArrayBuffer | null> {
  const key = `${url}/${z}/${x}/${y}`
  const hit = tiles.get(key)
  if (hit) {
    tiles.delete(key)
    tiles.set(key, hit) // most recently used last
    return hit
  }
  const loading = archive(url)
    .getZxy(z, x, y)
    .then((response) => response?.data ?? null)
  loading.catch(() => tiles.delete(key)) // try again next time
  tiles.set(key, loading)
  if (tiles.size > TILE_CACHE_SIZE) tiles.delete(tiles.keys().next().value!)
  return loading
}

let registered = false

/** Register the `pmtiles://` protocol with MapLibre (once). */
export function registerProtocol(): void {
  if (registered) return
  registered = true
  maplibregl.addProtocol(PROTOCOL, async (params) => {
    const match = /^pmtiles:\/\/(.+)\/(\d+)\/(\d+)\/(\d+)$/.exec(params.url)
    if (!match) throw new Error(`not a tile URL: ${params.url}`)
    const data = await tile(match[1], Number(match[2]), Number(match[3]), Number(match[4]))
    // a tile the archive doesn't have is transparent: an empty response draws nothing
    return { data: data ?? new ArrayBuffer(0) }
  })
}

/** The tile URL template MapLibre uses for a frame's archive. */
export function tileTemplate(url: string): string {
  return `${PROTOCOL}://${url}/{z}/{x}/{y}`
}

// --- which tiles are in view

function tileX(lon: number, zoom: number): number {
  return Math.floor(((lon + 180) / 360) * 2 ** zoom)
}

function tileY(lat: number, zoom: number): number {
  const rad = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180
  return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * 2 ** zoom)
}

/** The tiles of a layer MapLibre draws for a view: at the map's zoom (512 px tiles) clamped to the layer's, within
 * both the view and the layer's bounds. */
export function tilesInView(map: maplibregl.Map, layer: ForecastLayer): [number, number, number][] {
  const zoom = Math.max(layer.minzoom, Math.min(layer.maxzoom, Math.floor(map.getZoom())))
  const view = map.getBounds()
  const [west, south, east, north] = layer.bounds
  const w = Math.max(view.getWest(), west)
  const e = Math.min(view.getEast(), east)
  const s = Math.max(view.getSouth(), south)
  const n = Math.min(view.getNorth(), north)
  if (w >= e || s >= n) return []
  const found: [number, number, number][] = []
  for (let x = tileX(w, zoom); x <= tileX(e, zoom); x++) {
    for (let y = tileY(n, zoom); y <= tileY(s, zoom); y++) found.push([zoom, x, y])
  }
  return found
}

// --- prefetching a layer's frames for the view

/** Frames (by tiles URL) whose tiles in the current view are cached. */
export const ready = reactive(new Set<string>())

let generation = 0

/**
 * Fetch the tiles in view for every frame of a layer, in playback order from `fromIndex`, a few at a time. A new
 * call (a new view, layer or frame) replaces the previous one's queue; tiles already cached cost nothing.
 */
export function prefetch(urls: string[], fromIndex: number, inView: [number, number, number][]): void {
  const current = ++generation
  ready.clear()
  const order = urls.map((_, i) => urls[(fromIndex + i) % urls.length])
  const queue = order.flatMap((url) => inView.map((zxy) => [url, zxy] as const))
  const remaining = new Map(order.map((url) => [url, inView.length]))
  for (const url of order) if (!inView.length) ready.add(url)

  const done = (url: string) => {
    const left = (remaining.get(url) ?? 1) - 1
    remaining.set(url, left)
    if (left === 0 && current === generation) ready.add(url)
  }
  let next = 0
  const worker = async () => {
    while (current === generation && next < queue.length) {
      const [url, [z, x, y]] = queue[next++]
      try {
        await tile(url, z, x, y)
        done(url)
      } catch {
        // tried again when MapLibre draws it, or at the next prefetch
      }
    }
  }
  for (let i = 0; i < PREFETCH_CONCURRENCY; i++) void worker()
}

// --- the value under the cursor

interface ValueTile {
  width: number
  pixels: Uint8ClampedArray
}

const valueTiles = new Map<string, Promise<ValueTile | null>>()

async function decode(data: ArrayBuffer): Promise<ValueTile> {
  // the pixels are codes, not colors: they must come back exactly as stored
  const bitmap = await createImageBitmap(new Blob([data], { type: 'image/webp' }), {
    premultiplyAlpha: 'none',
    colorSpaceConversion: 'none',
  })
  const canvas = new OffscreenCanvas(bitmap.width, bitmap.height)
  const context = canvas.getContext('2d', { colorSpace: 'srgb' })!
  context.drawImage(bitmap, 0, 0)
  const { width, height } = bitmap
  const { data: pixels } = context.getImageData(0, 0, width, height)
  bitmap.close() // its width and height read 0 from here on
  return { width, pixels }
}

function valueTile(url: string, z: number, x: number, y: number): Promise<ValueTile | null> {
  const key = `${url}/${z}/${x}/${y}`
  let found = valueTiles.get(key)
  if (!found) {
    found = tile(url, z, x, y).then((data) => (data ? decode(data) : null))
    found.catch(() => valueTiles.delete(key))
    valueTiles.set(key, found)
    if (valueTiles.size > VALUE_TILE_CACHE_SIZE) valueTiles.delete(valueTiles.keys().next().value!)
  }
  return found
}

/**
 * The value at a point of a frame, from its value tiles (python `ValueEncoding`): the model cell's own number, in the
 * legend's units, or null where there's no data or no value tiles.
 */
export async function valueAt(layer: Pick<ForecastLayer, 'maxzoom'>, valuesUrl: string, encoding: ValueEncoding, [lon, lat]: LngLat): Promise<number | null> {
  const zoom = layer.maxzoom
  const scale = 2 ** zoom * TILE_SIZE
  const px = ((lon + 180) / 360) * scale
  const rad = (lat * Math.PI) / 180
  const py = ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * scale
  const x = Math.floor(px / TILE_SIZE)
  const y = Math.floor(py / TILE_SIZE)
  const found = await valueTile(valuesUrl, zoom, x, y)
  if (!found) return null
  const i = (Math.floor(py - y * TILE_SIZE) * found.width + Math.floor(px - x * TILE_SIZE)) * 4
  if (found.pixels[i + 3] === 0) return null
  const code = found.pixels[i] * 256 + found.pixels[i + 1] - 32768
  return code * encoding.scale + encoding.offset
}
