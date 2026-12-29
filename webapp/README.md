# upslope webapp

Vite + Vue 3 + TypeScript front end for upslope. The georegistration
page, which edits annotations through the server's admin API, is routed under
`/annotation`; the forecast map is under `/map`, and `/` redirects there.

```sh
npm install
npm run dev        # http://localhost:5173/map
npm run build      # type-check and bundle
npm run preview    # serve the production build
npm run typecheck
```

## Routes

| Path                              | Name               | Purpose                                      |
| --------------------------------- | ------------------ | -------------------------------------------- |
| `/`                               | `home`             | Redirects to `/map`                           |
| `/annotation`                     | `annotation`       | Georegistration tool, first image selected    |
| `/annotation/:maptype/:image`     | `annotation-image` | Same tool, deep-linked to one image           |
| `/map/:layer?`                    | `map`              | Forecast map, at a layer (a variable, e.g. `/map/snowfall-24h?model=hrrr_3km&hour=6&opacity=0.7&run=`, or `/map/avalanche`); bare `/map` opens on the default; `?point=lat,lon` opens that point's forecast; `?obs` draws weather stations over it |
| `/soundings/:station?`            | `soundings`        | Redirects to `/map?soundings=<station>`        |
| `/about`                          | `about`            | Redirects to `/map?about`                      |
| anything else                     | `not-found`        | 404                                           |

The layer rail and the model picker drive the router, so the current selection is always reflected in
the URL and can be shared.

The map is the app: there's no navbar. Along its top-right edge, round white
buttons (`src/components/MapButton.vue`, Lucide icons) open everything else over
it:

| Button | Opens |
| --- | --- |
| **Annotation** (pen) | The annotation page; shown only while an admin token is stored (the page still works by URL and asks for the token) |
| **Weather stations** (thermometer) | `StationsDialog`, at `?stations` (every station's last 24 hours) or `?stations=<id>` (one station's hourly table) |
| **Soundings** (microscope) | `SoundingsDialog`, at `?soundings=<station>` (a bare `?soundings`: the nearest station to Seattle) |
| **Menu** (with the status dot) | A dropdown: **Settings** (`SettingsDialog`), **About Upslope** (`AboutDialog`, at `?about`) and **Forecast status** (`RunStatusDialog`, below) |

Dialogs at a URL parameter (`?point=`, `?stations=`, `?soundings=`, `?about`;
`src/router/useQueryDialog.ts`) can be linked to and reloaded, and Back closes
them. The bottom-right corner holds MapLibre's zoom and compass buttons, the
basemap button above them in the same style (satellite imagery or the topo map,
remembered with the settings), and the scale bar.

**Settings** (`src/settings/`): log in or out (store or clear the token), pick
the theme and units, set the playback speed, turn the map's 3D terrain on or off
and pick a default model for the map. Settings are kept in `localStorage`, along
with whether the map's controls are collapsed, the basemap and where the map
last looked.

The look comes from design tokens: see [STYLE.md](STYLE.md) (colors, Geist,
theming Bootstrap, and the lint rules that keep them consistent).

## Icon

The logo, a glaciated volcano under a stacked lenticular cap cloud, sits beside
the About dialog's title and is the favicon:

| File | Use |
| --- | --- |
| `src/components/UpslopeMark.vue` | The mark in About (inline SVG, `size` prop in px, default 28), colored from the `--up-mark-*` tokens |
| `public/favicon.svg` | The favicon and the source for the two below; navy tile in dark mode, sky-blue tile in light mode (`prefers-color-scheme`) |
| `public/favicon.ico` | 16, 32 and 48 px, for browsers without SVG favicons |
| `public/apple-touch-icon.png` | 180 px, for iOS home screens |

Vite copies `public/` to the root of `dist/`, and `index.html` links all three.
To change the mark, see "Brand mark" in [STYLE.md](STYLE.md): the component and
the SVG share their shapes, and the ICO and PNG are rendered from the SVG.

The dot on the menu button and its **Forecast status** entry (green when every model synced, blue while the sync is
checking, amber if it's overdue or skipped a model, red if a model failed, from
`/fx/status` refreshed every minute, `src/forecast/status.ts`) opens
`RunStatusDialog`: when the sync last checked, then a collapsible
section per model, all collapsed when it opens, each with a summary badge in its
header; expanded, it shows the latest run, what the last check did (runs
archived and drawn, warnings, errors) and every kept run.

## Where the data comes from

Annotations come from the server's admin API (`/admin/georegistration`; see
`python/README.md`). The dev server proxies `/admin` to `localhost:8000`, so run
the local stack (`just up`, admin token `upslope-local-admin`) alongside
`npm run dev`.

The forecast status comes from the server (`/fx/status`; see `python/README.md`),
which the dev server also proxies to `localhost:8000`, as it does weather station
observations (`/obs`). Manifests and frames load
straight from the public bucket, at the status's `data_url`. Point forecasts come
from `/fx/point`, which needs the server's archive cache (`ARCHIVE_CACHE_DIR`).

To develop against production's forecasts instead of the local stack, point the
proxy there (the server has no CORS, so the browser can't call it directly); it
only reads:

```nu
with-env {VITE_PROXY_TARGET: "https://upslope.fly.dev"} { just web-dev }
```

## Forecast map

`/map` overlays the sync's map frames on a MapLibre GL map. It needs a
MapTiler API key in the repo-root `.env.local` (gitignored; see `.env.example`), which
`just` loads into the environment for `just web-dev` and `just web-build`:

```sh
VITE_MAPTILER_KEY=...
# VITE_FORECAST_BASE_URL=https://forecast-api.example  # defaults to /fx
```

The page fetches `<base>/status`, which lists the variables (layer ids shared
across models, from the server's config) and each model's layers, then the
selected model's run manifest (`<data_url>/<model>/<run>/manifest.json`), and
the other models' in the background so switching is instant.

The **layer rail** (`LayerRail.vue`) down the map's left edge picks the variable:
a round button per group (the config's `group`: Temperature, Wind,
Precipitation, Snow, Clouds), then the avalanche layer's (below), the group shown filled with the accent and its
layer's `short` label in a pill beside it. Hovering a group's button (or
tabbing to it) opens a tray of its layers' pills; clicking the button shows the
layer last shown from that group (remembered with the settings). On touch, with
no hover, tapping a group shows it and opens its tray, and tapping the shown
group or its pill toggles the tray. Keys 1–6 pick a group, and pressing the
shown group's key again steps through its layers. Groups and layers no model
can show are disabled. The panel's **Model** picker then picks among the models
that have the variable, each labeled with its run; ones with no frames in the
run shown are disabled. Switching to a variable the current model lacks switches to the
viewer's default model (set in Settings), else the config's `default_model`,
else the first model that has it; a layer with no `?model=` opens on the same
default. Switching models keeps the valid time, not the forecast hour, since
models' runs start at different times. Switching models or variables also keeps
the map where it is; it zooms to the new layer's domain only when that doesn't
cover the center of the view. A first visit opens on the Pacific Northwest; later
ones open where the viewer last looked (kept with the settings in localStorage).
The URL is `/map/<variable>?model=<model>`. By default each model's latest run is shown. `?run=2026-10-29T00Z`
shows that run instead (any run kept in storage, two days by default), with a
banner linking back to the latest; an unknown run lists the available ones.
Runs are published once complete, so there's nothing to preview while one is
coming in.

The basemap is MapTiler's `outdoor-v2` topo map, with MapTiler's satellite
imagery drawn over its landcover and hillshade but under its contours, roads,
trails and labels; the basemap button shows or hides the imagery (hidden, its
tiles aren't fetched, and the style never reloads). Each frame is a PMTiles archive of 512 px WebP tiles in Web
Mercator (see `python/README.md`), drawn as a MapLibre raster source through the
`pmtiles://` protocol (`src/forecast/tiles.ts`), beneath the basemap's labels,
with a burnt-orange outline around the frames' data (the manifest's `extent`:
the source grid's edges in its native projection). The **3D terrain** setting adds
MapTiler's terrain RGB tiles (1.5× exaggeration) and MapLibre's default sky, drapes the basemap and forecast over
it, but never tilts the camera: the map looks straight down until you ctrl-drag
or right-drag to tilt and rotate.

Tiles are read a tile at a time with range requests, through one byte cache that
MapLibre and the prefetcher share. Once the frame shown has drawn (and again
after the map moves), the tiles in view are prefetched for every frame of the
layer, in playback order from the current one and a few at a time, so the next
frames arrive first; the panel's timeline shades the frames that have arrived. Playback
keeps the frame shown and the next two as map layers, flipping which one is
visible, and advances one frame every 2 s by default (0.25–4 s, set in
Settings), skipping frames whose tiles aren't fetched yet. Space
plays/pauses, ←/→ step, and [ / ] lower and raise the overlay's opacity in 10%
steps (also the −/+ buttons; it's not a slider, so it isn't mistaken for the
timeline). The panel's top row shows each frame's valid time (the layer's `initialized`
time plus the frame's hour) in the viewer's own time zone, named in the label
(`src/time.ts`: the forecast area spans Pacific, Mountain and Alaska time), with
the offset alongside; the run
time (UTC) is in the model picker, and a run other than the latest gets a badge.
Under it, the **timeline** (`TimeSlider.vue`) is a thin bar spanning the run, by
time rather than frame number, with a tick at each local midnight, a line at
now, the loaded frames shaded and the time under the pointer on hover; click,
drag or arrow keys pick a frame. The model picker and opacity follow. The button
in the panel's top-left corner collapses it to the top row and the timeline,
which then runs along its bottom edge (remembered with the other settings);
neither moves when the panel toggles. The ⋮ beside the model picker holds extra
actions, shown only when there are any. On phones
the panel docks at the bottom, beside the zoom buttons, the legend goes under
the buttons along the top, and the scale bar is hidden.

Layers with a `legend` in their manifest (colors chosen by the sync, not an
upstream image) show it bottom left (top left on phones), with the model's
`attribution`. Layers with value tiles (`values`; see `python/README.md`) show
the value under the cursor in a tooltip, or under a tap on touch screens: the
value tile under the point is fetched the first time it's needed and decoded
exactly (no color management or premultiplied alpha), and the recent 64 are
kept for playback (`valueAt` in `src/forecast/tiles.ts`). **Annotate this frame**, in the ⋮
menu, appears only to admins and for layers with an annotation maptype (UW WRF).

### Avalanche layer

The rail's last group, **Avalanche** (`/map/avalanche`), shows every US and Canadian avalanche forecast zone instead
of a forecast layer, colored by its current rating on the North American Public Avalanche Danger Scale. The colors
are the NAC's (`--up-avy-*`, the same for both countries and both themes): gray outlined in blue where a center
publishes information but no rating, unfilled once a rating expires or a center is out of season, a black outline
around rated zones and a thick red one at Extreme. The panel shows when the forecasts were fetched and the opacity
(of the zones' fill); there's no model or timeline, so space and the arrow keys do nothing. The legend steps through
the scale. Hovering a zone names it with its rating. The forecast layer last shown stays loaded, hidden, so going
back to it is instant.

The forecasts come straight from the forecasters' public APIs, which allow cross-origin requests (the server isn't
involved), fetched when the layer is shown and again every 15 minutes while the page is visible
(`src/avalanche/api.ts`). If one country's fail, the other's still show, and the legend says which didn't load.

- **US** (`unitedStates.ts`): the National Avalanche Center's `https://api.avalanche.org/v2/public/products/map-layer`,
  every zone's polygon and rating in one call. Its issue and expiry times are UTC without a zone. A rating past its
  expiry is never shown, as the API asks.
- **Canada** (`canada.ts`): Avalanche Canada's API (`https://avcan-services-api.prod.avalanche.ca/forecasts/en`,
  which also carries Parks Canada's, Kananaskis' and Avalanche Québec's regions): `areas` (polygons) and `metadata`
  (ratings), joined on the area id. A region's rating is the highest of its alpine, treeline and below-treeline
  ratings in the forecast window covering now (`earlyseason` and `norating` are no rating); no window covering now
  means it has expired. Issue and expiry times are only in each region's bulletin (`products/<id>`), fetched when
  its popup opens.

Clicking a zone puts its forecast at the top of the point's menu (below): the danger icon (the
[danger scale's](https://github.com/NationalAvalancheCenter/north-american-public-avalanche-danger-scale), in
`src/assets/avalanche/`) and rating, any avalanche warning (US), the zone and its center (linked to the center's
site), when it was issued and expires (in the viewer's time zone), and **Full forecast**, the zone's forecast on the
center's site. The rail's icon is "Avalanche" by Universal Icons from the Noun Project (CC BY 3.0, credited in About;
`src/components/AvalancheIcon.vue`, see `src/assets/icons/README.md`).

### Point forecasts

A click (or tap) on the map drops a pin and opens a small menu for that point:
its coordinates, the layer's value there, and **Point forecast**. The menu closes
with Esc, a click elsewhere, or by moving the map. Outside the area point
forecasts cover (`domain` in `/fx/status`) the item is disabled. **Point forecast** adds
`?point=lat,lon` to the URL (so the forecast can be shared, and Back closes it)
and opens a dialog with every archived model's forecast at the point, from
`/fx/point` (see `python/README.md`), its times in the viewer's time zone (which
the dialog names). Its header shows the point's elevation from
the server's elevation model; typing another refetches with `elevation=`, since
temperatures are adjusted to it.

Below it, one chart per variable compares every model (ECharts,
`src/pointForecast/charts.ts`): temperature, freezing level, precipitation and
snowfall totals, snow depth, wind speed, gusts and direction, cloud cover,
humidity, dew point, solar radiation and pressure (hourly amounts and wind
components can be turned on under **Charts**). The charts share their time axis
and hover: a crosshair at one time shows on all of them, with the hovered
chart's tooltip listing every model's value. Hovering a line, or a model's chip
in the controls, emphasizes that model. The controls pick the models, the time
window (24 h to all) and whether the hours between a model's steps are filled.
Nights are shaded (sunrise and sunset computed for the point, `sun.ts`), a line
marks now, and reference lines mark freezing and, on the freezing level, the
point's elevation. Each chart's expand button shows it on its own, much bigger,
with the controls still applying. Each model keeps its series color everywhere
(`modelColor` in `src/theme/charts.ts`, from the `--up-series-*` tokens), and the
charts re-read their colors when the theme changes. GFS and RRFS report
a freezing level of 0 when it's below their terrain; the charts leave a gap
(issue #46).

A table under the charts lists each model's run, terrain height and adjustment,
and the models left out and why. The dialog, ECharts included, loads on first
use, so the map page doesn't download it. Heights and values show in the units chosen
in Settings (imperial by default; the server sends metric,
`src/pointForecast/units.ts`).

## Soundings

The Soundings dialog (`?soundings=<station>`) draws a skew-T log-P diagram of a station's most recent upper-air
sounding. Both come straight from the Iowa Environmental Mesonet, which allows
cross-origin requests: the station list from
`https://mesonet.agron.iastate.edu/geojson/network/RAOB.geojson` (stations whose
archive is still open) and the profile from `/json/raob.py?station=…&ts=…`, trying
the latest 00Z and 12Z launches and going back up to two days. `src/soundings/api.ts`
converts levels to the chart's units (wind from knots to m/s) and drops those
without a temperature and dewpoint.

The station picker searches by id, name and state and lists stations nearest
Seattle first, with distances in miles; the dialog opens on the nearest one.
Station elevation and heights on the chart are in feet; the chart draws
temperatures in °C and wind in knots.

The chart is [skewt-plus](https://www.npmjs.com/package/skewt-plus), which also draws
a parcel trace, LCL and cloud levels, moist adiabats and isohumes, and its own
controls. It's a plain script that sets `window.SkewT`; `src/soundings/skewt.ts`
loads it, types the parts used, switches its heights to feet and cleans up after
it. Press and drag on the chart to read a level's values.

## Weather stations

The Weather stations dialog shows observations from the server's `/obs` API
(`src/stations/api.ts`; see "Observations API" in `python/README.md`): NWAC's
stations, SNOTEL, and *sites*, the server's views that combine a site's stations
(a study plot's snow with the ridge-top's wind). The server normalizes every
network into metric units on an hourly axis; the dialog only converts to the
Settings units (`src/stations/display.ts`: snow depth in in or cm, SWE in in or
mm, the rest as point forecasts show them).

- **`?stations`**: every station's last 24 hours (`/obs/latest?hours=24`) in one
  sortable table: NWAC's stations and sites first, then the SNOTEL stations NWAC
  uses (those its snowobs feed lists, `listed_by: ["nwac"]`), then the other
  SNOTEL stations, nearest the map's centre first within each
  (`stationPriority` in `src/stations/display.ts`); sorting by a column
  replaces that order until **Default order** restores it. It shows temperature now, low and high,
  precipitation, the change in snow depth and SWE, NWAC's 24-hour new snow, the
  peak gust with the wind's direction, and how long ago it reported (stale after
  three hours). It filters by name and network; a value opens the station with
  its columns highlighted (`?stations=<id>:<variable>`).
- **`?stations=<id>`**: the station's network, elevation and coordinates (a
  link that closes the dialog, flies the map to the station and turns the
  stations on), its headline values, then its hourly table
  (`/obs/stations/<id>/timeseries`) over 24 hours, 3 days or 7 days, newest
  first, with like columns grouped (temperature, RH, wind, precipitation, snow,
  SWE…) and, for a site, a column per station. Hours are in the station's time
  zone, with a row per day. 24-hour precipitation and changes are worked out
  from the hourly values; values the server flags as out of range are struck
  through. **CSV** downloads the same hours.

A 24-hour precipitation total missing some hours (in the table, the overview or
the headline) is still shown, marked with an asterisk; hovering says how many
of the 24 hours it has.

### Stations on the map

A toggle below the layer rail (or the **S** key) draws a dot per weather station
over whichever layer is shown, the avalanche layer too (`src/stations/layer.ts`).
It's kept with the settings and mirrored into the URL as `?obs`, so a link with
it turns it on. Dots are colored by network (NWAC, SNOTEL; `markerKind` is the
one place to color them by something else, such as what a station measures) and
are hollow once a station hasn't reported for three hours. A site is one dot in
place of its stations', and inactive stations aren't drawn. Hovering a dot shows
a tile with the station's name, network, elevation, last report and its
overview's 24-hour headline values; clicking (or tapping, on touch) opens it in
the dialog (`?stations=<id>`). The legend lists the colors under the layer's.

The dialog and the overlay share what they load (`src/stations/observations.ts`):
the catalog and every station's 24-hour summary are loaded once whichever opens
first, then again every 5 minutes while either is open and the page is visible
(the stations loop checks every 15), and when one opens once they're that old.

The station picker (`src/components/StationPicker.vue`, shared with the
soundings dialog) searches every station and site by name, region and network,
and lists them in the overview's default order.

## Annotation page

The page asks for the admin token (kept in `localStorage` until you log out in
Settings) and loads the
shared draft. `src/annotation/store.ts` holds the draft as the server last
returned it: every change is a request, and the response replaces the whole
document, so the browser never edits it locally. Destructive changes (deleting a
point or image, discarding, restoring) send the draft revision and reload if
someone else changed the draft first.

- Click the image to annotate a pixel; click a marker to edit or remove it.
- **Add image** promotes a forecast frame (layer and hour) from the model's latest run;
  so does **Annotate this frame** on `/map` when a token is set.
- The fit card shows the maptype's mean error against its threshold, which can
  be changed there; the table shows each point's error.
- **Publish** shows every maptype's fit, takes an optional note, and reports
  threshold warnings. The next sync check (every 15 minutes) uses the published annotations.
- **History** lists published versions and restores one into the draft;
  **Discard changes** resets the draft to what is published.

## Layout

```
src/router/                    Route table; useQueryDialog (dialogs opened by a URL parameter)
src/components/                MapButton (round buttons over the map), StationPicker (searchable combobox), AboutDialog, UpslopeMark (the logo), AvalancheIcon
src/views/                     One component per route
src/forecast/
  types.ts                     Forecast API types (status, run manifests) and map layers
  api.ts                       Forecast API (VITE_FORECAST_BASE_URL), ?run= parsing
  selection.ts                 Which variable and model to show; the pickers' options
  usePlayback.ts               Frame selection, playback, preloading
  components/                  ForecastMap (MapLibre), LayerRail, MapControls, TimeSlider, PlaybackButtons, RunStatusDialog
src/admin/
  token.ts                     Admin token (localStorage) and prompt state
  api.ts                       Authenticated requests; 401/403/412 handling
  TokenDialog.vue              Token prompt
src/stations/
  types.ts                     /obs responses
  api.ts                       Observations API requests
  observations.ts              The catalog and summaries, shared by the dialog and the map, kept fresh while shown
  display.ts                   Display units, the headlines, the hourly table's column groups and derived values
  layer.ts                     The stations' dots on the map (MapLibre circles) and the station under a point
  components/                  StationsDialog, StationsOverview (every station), StationTable (one station's hours),
                               StationTooltip (a dot's hover tile), StationsLegend
src/soundings/
  api.ts                       IEM stations and soundings, unit conversion
  skewt.ts                     Typed wrapper over skewt-plus
  components/                  SoundingsDialog, SkewTChart
src/pointForecast/
  types.ts                     /fx/point response
  point.ts                     ?point= parsing
  units.ts                     Display units (imperial/metric) and formatting
  charts.ts                    Which charts, and each one's ECharts option
  sun.ts                       Sunrise and sunset, for night shading
  components/                  PointMenu (the map click menu), PointForecastDialog, PointForecastControls,
                               ForecastChart
src/avalanche/
  zone.ts                      A zone as the map shows it, the danger scale's labels, colors and icons
  unitedStates.ts, canada.ts   Each country's API to zones (ratings as of now; expired ones dropped)
  api.ts                       The avalanche layer's id and rail group; both countries' zones, refreshed
  layer.ts                     The zones on the map (MapLibre fill and outline) and the zone under a point
  components/                  ZoneForecast (a zone's forecast in the point menu), AvalancheLegend
src/settings/
  settings.ts                  Viewer preferences (localStorage)
  SettingsDialog.vue           Login/logout, theme, playback speed, units and default model
src/styles/
  tokens.css                   Design tokens (--up-*): every color, both themes, and the font
  bootstrap-theme.scss         Bootstrap compiled and themed from the tokens
src/theme/
  useTheme.ts                  Dark/light theme (data-bs-theme), kept in localStorage
  charts.ts                    Chart and map colors from the tokens (model series, chrome, status)
src/annotation/
  types.ts                     Admin API document and dialog payload types
  api.ts                       /admin/georegistration client
  store.ts                     The shared draft, as last returned by the server
  useBootstrapModal.ts         Bootstrap modal bound to a reactive flag
  components/                  ImageStage, tables, annotate/promote/publish/history dialogs
```
