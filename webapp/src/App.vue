<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import { RouterView } from 'vue-router'
import TokenDialog from '@/admin/TokenDialog.vue'
import RunStatusDialog from '@/forecast/components/RunStatusDialog.vue'
import { forecastStatus, refreshStatus } from '@/forecast/status'
import SettingsDialog from '@/settings/SettingsDialog.vue'
import { settingsDialog } from '@/settings/settings'

/** How often the map's Model runs button refreshes its status dot. */
const STATUS_REFRESH_MS = 60_000
let statusTimer: number | undefined

onMounted(() => {
  void refreshStatus()
  statusTimer = window.setInterval(() => void refreshStatus(), STATUS_REFRESH_MS)
})

onBeforeUnmount(() => window.clearInterval(statusTimer))
</script>

<template>
  <!-- The map is the app: there's no navbar, and everything else opens over the map from its buttons. -->
  <main>
    <RouterView />
  </main>
  <TokenDialog />
  <SettingsDialog v-model:open="settingsDialog.open" />
  <RunStatusDialog v-model:open="forecastStatus.dialogOpen" />
</template>
