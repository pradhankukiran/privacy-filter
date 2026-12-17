<template>
  <div class="q-pa-md">
    <q-input
      v-model="text"
      type="textarea"
      outlined
      autogrow
      input-style="min-height: 170px"
      label="Paste text to redact"
      placeholder="My name is Alice Smith and my email is alice@example.com..."
      :disable="loading"
      @keydown.ctrl.enter.prevent="submit"
      @keydown.meta.enter.prevent="submit"
    />

    <div class="row items-center q-col-gutter-sm q-mt-md">
      <div class="col-auto">
        <q-btn
          color="primary"
          size="lg"
          icon="auto_fix_high"
          label="Redact text"
          :loading="loading"
          :disable="!text.trim()"
          @click="submit"
        />
      </div>
      <div v-if="text || result" class="col-auto">
        <q-btn
          flat
          color="grey-8"
          icon="clear_all"
          label="Clear"
          :disable="loading"
          @click="clearAll"
        />
      </div>
    </div>

    <template v-if="result">
      <q-separator class="q-my-lg" />

      <div class="row items-center justify-between q-col-gutter-sm q-mb-md">
        <div class="col-12 col-md-auto row q-gutter-xs items-center">
          <q-chip
            icon="search"
            :color="result.detected_spans.length ? 'primary' : 'grey-7'"
            text-color="white"
          >
            {{ result.detected_spans.length }} span(s)
          </q-chip>
          <q-chip
            v-for="label in labels"
            :key="label"
            :color="labelColor(label)"
            text-color="white"
          >
            {{ labelTitle(label) }}
          </q-chip>
          <span v-if="!result.detected_spans.length" class="text-caption text-grey-7">
            No personal data detected
          </span>
        </div>
      </div>

      <q-banner
        v-if="result.warning"
        rounded
        class="bg-orange-1 text-orange-9 q-mb-md"
      >
        <template #avatar>
          <q-icon name="warning" color="orange-9" />
        </template>
        {{ result.warning }}
      </q-banner>

      <div class="row q-col-gutter-md">
        <div class="col-12 col-lg-7">
          <q-card class="shadow-1 full-height">
            <q-card-section class="row items-center justify-between q-py-sm">
              <div class="text-subtitle1 text-weight-medium">Result</div>
              <q-btn
                flat
                color="primary"
                icon="content_copy"
                label="Copy"
                @click="copy"
              />
            </q-card-section>
            <q-separator />
            <q-card-section>
              <div class="redacted-output">{{ result.redacted_text }}</div>
            </q-card-section>
          </q-card>
        </div>

        <div class="col-12 col-lg-5">
          <q-card class="shadow-1 full-height">
            <q-card-section class="q-py-sm">
              <div class="text-subtitle1 text-weight-medium">Detected spans</div>
            </q-card-section>
            <q-separator />
            <q-list v-if="result.detected_spans.length" separator class="manifest-scroll">
              <q-item v-for="(span, idx) in result.detected_spans" :key="idx">
                <q-item-section avatar>
                  <q-avatar
                    square
                    rounded
                    size="36px"
                    :color="labelColor(span.label)"
                    text-color="white"
                  >
                    <q-icon name="label" size="18px" />
                  </q-avatar>
                </q-item-section>
                <q-item-section>
                  <q-item-label class="row items-center q-gutter-xs">
                    <q-chip
                      :color="labelColor(span.label)"
                      text-color="white"
                      dense
                      size="sm"
                      class="q-ma-none"
                    >
                      {{ labelTitle(span.label) }}
                    </q-chip>
                    <span class="text-caption text-grey-7">
                      chars {{ span.start }}–{{ span.end }}
                    </span>
                  </q-item-label>
                  <q-item-label caption>
                    <span class="mono text-body2">{{ span.text }}</span>
                  </q-item-label>
                </q-item-section>
              </q-item>
            </q-list>
            <q-card-section v-else class="text-center text-grey-7 q-py-lg">
              <q-icon name="verified_user" size="40px" color="positive" />
              <div class="q-mt-sm">No personal data detected</div>
            </q-card-section>
          </q-card>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useQuasar } from 'quasar'
import { labelColor, labelTitle } from '../labels'

const $q = useQuasar()
const text = ref('')
const loading = ref(false)
const result = ref(null)

const labels = computed(() => {
  if (!result.value) return []
  return [...new Set(result.value.detected_spans.map((s) => s.label))]
})

async function submit() {
  if (!text.value.trim()) return
  loading.value = true
  try {
    const response = await fetch('/api/redact', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text.value })
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.detail || `Request failed (${response.status})`)
    }
    result.value = await response.json()
    $q.notify({
      type: result.value.detected_spans.length ? 'positive' : 'info',
      message: result.value.detected_spans.length
        ? `Redacted ${result.value.detected_spans.length} span(s).`
        : 'No personal data detected.'
    })
  } catch (error) {
    $q.notify({ type: 'negative', message: error.message })
  } finally {
    loading.value = false
  }
}

async function copy() {
  try {
    await navigator.clipboard.writeText(result.value.redacted_text)
    $q.notify({ type: 'positive', message: 'Copied redacted text.' })
  } catch {
    $q.notify({ type: 'negative', message: 'Copy failed.' })
  }
}

function clearAll() {
  text.value = ''
  result.value = null
}
</script>
