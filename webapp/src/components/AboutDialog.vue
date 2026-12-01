<script setup lang="ts">
import { ref } from 'vue'
import { useBootstrapModal } from '@/annotation/useBootstrapModal'
import UpslopeMark from '@/components/UpslopeMark.vue'

/** What Upslope is and who it builds on, over the map (`?about`). */
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ soundings: [] }>()

const element = ref<HTMLElement | null>(null)
useBootstrapModal(element, open, () => (open.value = false))
</script>

<template>
  <div ref="element" class="modal fade" tabindex="-1" aria-labelledby="about-title">
    <div class="modal-dialog modal-lg modal-fullscreen-md-down modal-dialog-scrollable">
      <div class="modal-content">
        <div class="modal-header">
          <h5 id="about-title" class="modal-title d-flex align-items-center gap-2">
            <UpslopeMark :size="28" />
            About Upslope
          </h5>
          <button type="button" class="btn-close" aria-label="Close" @click="open = false"></button>
        </div>
        <div class="modal-body about-body">
          <p class="lead">
            In the Pacific Northwest, the best snow often falls after the storm. As a cold front clears, moist ocean air
            keeps driving into the Cascades and is forced upslope, cooling and squeezing out bands of fresh snow. These
            orographic showers are fickle: one drainage gets a foot while the next stays dry. Upslope tracks the wind,
            moisture, and freezing levels behind them, so you know where it’s piling up.
          </p>

          <h2 class="h5 mt-4">How it works</h2>
          <p>
            Twice a day the University of Washington runs a high-resolution weather model (WRF) over the Pacific
            Northwest and publishes its output as forecast images. Upslope downloads those images and georegisters them:
            reference points tie pixels in each image to real latitude and longitude, and a fitted transform reprojects
            the whole frame onto a web map.
          </p>
          <p>
            The map lays each forecast variable over satellite imagery or a topo map and
            optional 3D terrain, so you can see precipitation, wind and freezing levels against the actual ridgelines and
            drainages. Step or play through the forecast hours to watch showers form and drift behind a front. Times are
            shown in your own time zone, computed from each model run’s start time.
          </p>

          <h2 class="h5 mt-4">Credits</h2>
          <dl class="credits">
            <dt>Cameron Derwin</dt>
            <dd>Built and maintains Upslope.</dd>

            <dt>
              <a href="https://atmos.washington.edu/" target="_blank" rel="noopener">UW Atmospheric Sciences</a>
            </dt>
            <dd>
              Runs the <a href="https://a.atmos.washington.edu/wrfrt/" target="_blank" rel="noopener">UW WRF</a> regional
              forecast model and publishes the forecast imagery that Upslope maps.
            </dd>

            <dt><a href="https://dynamical.org/" target="_blank" rel="noopener">dynamical.org</a></dt>
            <dd>
              Publishes the GFS, HRRR, RRFS, ECMWF AIFS and HRDPS forecast data that Upslope renders, as open datasets.
            </dd>

            <dt><a href="https://mesonet.agron.iastate.edu/" target="_blank" rel="noopener">Iowa Environmental Mesonet</a></dt>
            <dd>
              Archives the upper-air soundings (weather balloon launches) shown on the
              <a href="#" @click.prevent="emit('soundings')">soundings</a> view.
            </dd>

            <dt><a href="https://avalanche.org/" target="_blank" rel="noopener">National Avalanche Center</a></dt>
            <dd>
              Publishes every US avalanche center's forecast zones and danger ratings, and the North American Public
              Avalanche Danger Scale's icons, shown on the avalanche layer.
            </dd>

            <dt><a href="https://avalanche.ca/" target="_blank" rel="noopener">Avalanche Canada</a></dt>
            <dd>
              Publishes the Canadian forecast regions and danger ratings (its own, Parks Canada's, Kananaskis' and
              Avalanche Québec's) on the avalanche layer.
            </dd>

            <dt>
              <a href="https://thenounproject.com/icon/avalanche-63117/" target="_blank" rel="noopener">Universal Icons</a>
            </dt>
            <dd>
              The avalanche layer's icon, “Avalanche”, from the Noun Project, under
              <a href="https://creativecommons.org/licenses/by/3.0/" target="_blank" rel="noopener">CC BY 3.0</a>.
            </dd>

            <dt><a href="https://nwac.us/" target="_blank" rel="noopener">Northwest Avalanche Center (NWAC)</a></dt>
            <dd>
              Avalanche forecasting and mountain weather for the Cascades and Olympics, and an inspiration for this project.
              Always check the NWAC forecast before heading into avalanche terrain.
            </dd>
          </dl>

          <p class="small text-body-secondary mt-4 mb-0">
            Upslope is an independent project and is not affiliated with or endorsed by the University of Washington,
            dynamical.org, the Iowa Environmental Mesonet, the National Avalanche Center, Avalanche Canada or NWAC.
            Forecasts are model output and can be wrong.
          </p>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* Generous side margins: the text reads as a page, not a panel. */
.about-body {
  padding-inline: clamp(1.25rem, 9%, 5.5rem);
}

.credits dt {
  font-weight: 600;
}

.credits dd {
  margin-bottom: 1rem;
  color: var(--bs-secondary-color);
}
</style>
