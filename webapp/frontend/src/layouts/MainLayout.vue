<template>
  <q-layout view="hHh lpR fFf">
    <q-header elevated color="primary">
      <div class="app-header-inner">
        <q-toolbar>
          <q-icon name="shield" size="26px" />
          <q-toolbar-title class="text-weight-medium q-ml-sm">Privacy Filter</q-toolbar-title>
          <q-btn
            flat
            round
            dense
            :icon="dark ? 'light_mode' : 'dark_mode'"
            aria-label="Toggle dark mode"
            @click="toggleDark"
          />
        </q-toolbar>
        <q-tabs
          dense
          align="left"
          active-color="white"
          indicator-color="white"
          class="text-grey-4 q-px-sm"
        >
          <q-route-tab
            :to="{ name: 'documents' }"
            exact
            icon="folder_copy"
            label="Documents"
          />
          <q-route-tab :to="{ name: 'text' }" icon="notes" label="Plain text" />
        </q-tabs>
      </div>
    </q-header>

    <q-page-container>
      <router-view />
    </q-page-container>
  </q-layout>
</template>

<script setup>
import { ref } from 'vue'
import { useQuasar } from 'quasar'

const $q = useQuasar()
const dark = ref($q.dark.isActive)

function toggleDark() {
  dark.value = !dark.value
  $q.dark.set(dark.value)
}
</script>
