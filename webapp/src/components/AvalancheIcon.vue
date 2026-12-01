<script setup lang="ts">
import icon from '@/assets/icons/avalanche.png'

/**
 * An avalanche (a peak shedding a powder cloud), drawn in the current text color like the Lucide icons beside it:
 * the picture is a mask over `currentColor`. "Avalanche" by Universal Icons, from the Noun Project (CC BY 3.0),
 * credited in About.
 */
</script>

<template>
  <span class="lucide avalanche-icon" :style="{ '--icon': `url(${icon})` }" aria-hidden="true"></span>
</template>

<style scoped>
.avalanche-icon {
  display: inline-block;
  width: 24px;
  height: 24px;
  background-color: currentColor;
  mask: var(--icon) center / contain no-repeat;
}
</style>
