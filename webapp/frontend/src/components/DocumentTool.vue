<template>
  <div class="q-pa-md">
    <div>
      <q-uploader
        ref="uploaderRef"
        multiple
        flat
        bordered
        color="primary"
        text-color="white"
        accept=".pdf,.docx,.xlsx,.pptx,.png,.jpg,.jpeg,.tiff,.webp,.bmp,.gif,.txt,.md,.csv,.json,.log,.xml,.html,.zip,.mp3,.wav,.mp4,.mov,.mkv"
        label="Drag files here or click + to add"
        :auto-upload="false"
        hide-upload-btn
        no-thumbnails
        :max-files="25"
        :max-file-size="50 * 1024 * 1024"
        :disable="loading"
        class="full-width uploader-box"
        @added="onUploaderChanged"
        @removed="onUploaderChanged"
        @rejected="onRejected"
      />

      <div class="q-mt-md row items-center q-gutter-sm">
        <q-btn
          color="primary"
          size="lg"
          icon="auto_fix_high"
          label="Redact files"
          :loading="loading"
          :disable="!files.length"
          @click="submit"
        />
        <q-btn
          v-if="files.length"
          flat
          color="grey-8"
          icon="clear_all"
          label="Clear"
          :disable="loading"
          @click="clearSelection"
        />
        <q-linear-progress
          v-if="loading"
          indeterminate
          color="primary"
          rounded
          class="col"
        />
      </div>
    </div>

    <template v-if="result">
      <q-separator class="q-my-lg" />

      <div class="row q-col-gutter-md q-mb-md">
        <div v-for="stat in statCards" :key="stat.label" class="col-6 col-sm-4 col-lg-2">
          <q-card class="shadow-1 full-height">
            <q-card-section class="row items-center no-wrap q-gutter-sm q-pa-md">
              <q-avatar :color="stat.color" text-color="white" :icon="stat.icon" size="40px" />
              <div style="min-width: 0">
                <div class="text-h6 text-weight-bold">{{ stat.value }}</div>
                <div class="text-caption text-grey-7">{{ stat.label }}</div>
              </div>
            </q-card-section>
          </q-card>
        </div>
      </div>

      <div class="row items-center justify-between q-col-gutter-sm q-mb-md">
        <div class="col-12 col-md-auto row q-gutter-xs items-center">
          <q-chip
            v-for="chip in categoryChips"
            :key="chip.label"
            :color="labelColor(chip.label)"
            text-color="white"
            dense
          >
            {{ labelTitle(chip.label) }}: {{ chip.count }}
          </q-chip>
          <span v-if="!categoryChips.length" class="text-caption text-grey-7">
            No personal data detected
          </span>
        </div>
        <div class="col-12 col-md-auto row q-gutter-sm">
          <q-btn
            v-if="outputs.length"
            color="secondary"
            icon="folder_zip"
            label="Download all (ZIP)"
            @click="downloadUrl(result.zip_url)"
          />
          <q-btn
            outline
            color="primary"
            icon="data_object"
            label="Manifest JSON"
            @click="downloadManifest"
          />
          <q-btn
            outline
            color="primary"
            icon="table_view"
            label="Manifest CSV"
            @click="downloadUrl(result.manifest_csv_url)"
          />
        </div>
      </div>

      <div v-if="outputs.length" class="row items-center q-gutter-sm q-mb-md">
        <span class="text-caption text-grey-7">Outputs:</span>
        <q-btn
          v-for="out in outputs"
          :key="out.index"
          outline
          dense
          color="primary"
          icon="download"
          :label="out.name"
          class="output-btn"
          @click="downloadUrl(resultBase + '/files/' + out.index)"
        />
      </div>

      <div class="row q-col-gutter-md">
        <div :class="previewFile ? 'col-12 col-xl-8' : 'col-12'">
          <q-card class="shadow-1">
            <q-card-section class="q-py-sm">
              <div class="text-subtitle1 text-weight-medium">Manifest</div>
            </q-card-section>
            <q-separator />
            <q-list separator class="manifest-scroll">
              <q-expansion-item
                v-for="(item, idx) in manifest.items"
                :key="idx"
                header-class="q-py-sm"
              >
                <template #header>
                  <q-item-section avatar>
                    <q-avatar :color="statusColor(item.status)" text-color="white" size="36px">
                      <q-icon :name="statusIcon(item.status)" size="18px" />
                    </q-avatar>
                  </q-item-section>
                  <q-item-section>
                    <q-item-label class="mono text-weight-medium ellipsis">
                      {{ item.input }}
                    </q-item-label>
                    <q-item-label caption>
                      <div class="row items-center q-gutter-xs q-mt-xs">
                        <q-badge outline color="grey-8">
                          {{ item.type.toUpperCase() }}
                        </q-badge>
                        <q-badge :color="statusColor(item.status)">
                          {{ statusLabel(item.status) }}
                        </q-badge>
                        <q-badge v-if="totalSpans(item)" color="primary">
                          {{ totalSpans(item) }} span(s)
                        </q-badge>
                        <q-badge v-if="item.ocr_used" color="deep-orange">
                          OCR
                        </q-badge>
                        <q-badge
                          v-if="item.metadata_removed && item.metadata_removed.length"
                          color="indigo-1"
                          text-color="indigo-9"
                        >
                          {{ item.metadata_removed.length }} metadata
                        </q-badge>
                      </div>
                    </q-item-label>
                  </q-item-section>
                </template>

                <div class="q-pa-md">
                  <q-banner
                    v-if="item.error"
                    dense
                    rounded
                    class="bg-red-1 text-red-9 q-mb-sm"
                  >
                    <template #avatar>
                      <q-icon name="error" color="red-9" />
                    </template>
                    <span class="mono text-caption">{{ item.error }}</span>
                  </q-banner>

                  <q-banner
                    v-for="w in item.warnings || []"
                    :key="w"
                    dense
                    rounded
                    class="bg-orange-1 text-orange-9 q-mb-xs"
                  >
                    <template #avatar>
                      <q-icon name="warning" color="orange-9" />
                    </template>
                    {{ w }}
                  </q-banner>

                  <div v-if="item.metadata_removed && item.metadata_removed.length" class="q-mt-md">
                    <div class="text-overline text-grey-7">Metadata &amp; hidden content handled</div>
                    <div class="row q-gutter-xs">
                      <q-chip
                        v-for="m in item.metadata_removed"
                        :key="m"
                        dense
                        size="sm"
                        color="indigo-1"
                        text-color="indigo-9"
                        icon="cleaning_services"
                      >
                        {{ m }}
                      </q-chip>
                    </div>
                  </div>

                  <div v-if="item.spans && item.spans.length" class="q-mt-md">
                    <div class="text-overline text-grey-7">Detected spans</div>
                    <q-table
                      :rows="item.spans"
                      :columns="spanColumns"
                      row-key="index"
                      dense
                      flat
                      bordered
                      :rows-per-page-options="[0]"
                      hide-bottom
                      class="span-table-scroll"
                    >
                      <template #body-cell-label="props">
                        <q-td :props="props">
                          <q-chip
                            :color="labelColor(props.row.label)"
                            text-color="white"
                            dense
                            size="sm"
                            class="q-ma-none"
                          >
                            {{ labelTitle(props.row.label) }}
                          </q-chip>
                        </q-td>
                      </template>
                      <template #body-cell-text="props">
                        <q-td :props="props">
                          <span class="mono text-body2">{{ props.row.text }}</span>
                        </q-td>
                      </template>
                      <template #body-cell-location="props">
                        <q-td :props="props" class="text-grey-7">
                          {{ spanLocation(props.row) }}
                        </q-td>
                      </template>
                      <template #body-cell-offsets="props">
                        <q-td :props="props" class="text-grey-7">
                          <span class="mono">{{ props.row.start }}–{{ props.row.end }}</span>
                        </q-td>
                      </template>
                      <template #body-cell-confidence="props">
                        <q-td :props="props" class="text-grey-7">
                          {{
                            props.row.ocr_confidence !== undefined
                              ? props.row.ocr_confidence.toFixed(3)
                              : ''
                          }}
                        </q-td>
                      </template>
                    </q-table>
                  </div>
                  <div v-else class="text-caption text-grey-7 q-mt-sm">
                    No detected personal data.
                  </div>
                </div>
              </q-expansion-item>
            </q-list>
          </q-card>
        </div>

        <div v-if="previewFile" class="col-12 col-xl-4">
          <q-card class="shadow-1">
            <q-card-section class="q-py-sm">
              <div class="text-subtitle1 text-weight-medium">PDF preview</div>
            </q-card-section>
            <q-separator />
            <q-card-section class="preview-scroll">
              <PdfPreview :file="previewFile" :spans="[]" />
            </q-card-section>
          </q-card>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import PdfPreview from './PdfPreview.vue'
import { labelColor, labelTitle } from '../labels'

const $q = useQuasar()
const files = ref([])
const loading = ref(false)
const result = ref(null)
const previewFile = ref(null)
const uploaderRef = ref(null)

const spanColumns = [
  { name: 'label', label: 'Category', field: 'label', align: 'left' },
  { name: 'text', label: 'Detected text', field: 'text', align: 'left' },
  { name: 'location', label: 'Location', field: 'location', align: 'left' },
  { name: 'offsets', label: 'Offsets', field: 'start', align: 'left' },
  { name: 'confidence', label: 'OCR conf.', field: 'ocr_confidence', align: 'left' }
]

const manifest = computed(() => result.value?.manifest)
const outputs = computed(() => result.value?.outputs || [])
const resultBase = computed(() => (result.value ? `/api/jobs/${result.value.job_id}` : ''))

const categoryChips = computed(() => {
  if (!result.value) return []
  return Object.entries(result.value.manifest.summary.by_category).map(([label, count]) => ({
    label,
    count
  }))
})

const statCards = computed(() => {
  if (!result.value) return []
  const s = result.value.manifest.summary
  return [
    { label: 'Items', value: s.items_total, icon: 'folder', color: 'primary' },
    { label: 'Redacted', value: s.redacted, icon: 'auto_fix_high', color: 'deep-purple' },
    { label: 'Spans found', value: s.spans_total, icon: 'search', color: 'teal' },
    { label: 'Clean', value: s.clean, icon: 'verified_user', color: 'positive' },
    { label: 'Media flagged', value: s.skipped_media, icon: 'movie', color: 'orange-8' },
    { label: 'Unreadable', value: s.unreadable, icon: 'error', color: 'negative' }
  ]
})

function onUploaderChanged() {
  files.value = [...(uploaderRef.value?.files || [])]
  result.value = null
  previewFile.value = null
}

function onRejected(rejectedEntries) {
  $q.notify({
    type: 'warning',
    message: `${rejectedEntries.length} file(s) rejected (max 25 files, 50 MB each or disallowed type).`
  })
}

function clearSelection() {
  uploaderRef.value?.reset()
  files.value = []
  result.value = null
  previewFile.value = null
}

function statusColor(status) {
  switch (status) {
    case 'redacted': return 'primary'
    case 'clean': return 'positive'
    case 'skipped_media': return 'orange-8'
    case 'unreadable': return 'negative'
    case 'unsupported': return 'grey-7'
    default: return 'grey'
  }
}

function statusIcon(status) {
  switch (status) {
    case 'redacted': return 'auto_fix_high'
    case 'clean': return 'verified_user'
    case 'skipped_media': return 'movie'
    case 'unreadable': return 'error_outline'
    case 'unsupported': return 'help_outline'
    default: return 'description'
  }
}

function statusLabel(status) {
  switch (status) {
    case 'redacted': return 'Redacted'
    case 'clean': return 'Clean'
    case 'skipped_media': return 'Media flagged'
    case 'unreadable': return 'Unreadable'
    case 'unsupported': return 'Unsupported'
    default: return status
  }
}

function totalSpans(item) {
  return Object.values(item.span_counts || {}).reduce((a, b) => a + b, 0)
}

function spanLocation(span) {
  if (span.page !== undefined) return `Page ${span.page}${span.ocr ? ' (OCR)' : ''}`
  if (span.cell !== undefined) return span.cell
  if (span.location !== undefined) return span.location
  if (span.offset !== undefined) return 'text'
  return ''
}

function downloadUrl(url) {
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = ''
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
}

function downloadManifest() {
  const blob = new Blob([JSON.stringify(manifest.value, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  downloadUrl(url)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function loadPreview(data) {
  previewFile.value = null
  const pdfs = data.outputs.filter((o) => o.mime === 'application/pdf')
  if (pdfs.length !== 1) return
  try {
    const out = pdfs[0]
    const response = await fetch(`/api/jobs/${data.job_id}/files/${out.index}`)
    if (!response.ok) return
    const blob = await response.blob()
    previewFile.value = new File([blob], out.name, { type: 'application/pdf' })
  } catch {
    // preview is optional
  }
}

async function submit() {
  if (!files.value.length) return
  loading.value = true
  result.value = null
  previewFile.value = null
  try {
    const form = new FormData()
    for (const file of files.value) form.append('files', file, file.name)
    const response = await fetch('/api/process', { method: 'POST', body: form })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.detail || `Request failed (${response.status})`)
    }
    const data = await response.json()
    data.manifest.items = data.manifest.items.map((item) => ({
      ...item,
      spans: (item.spans || []).map((span, i) => ({ ...span, index: i }))
    }))
    result.value = data
    $q.notify({
      type: data.manifest.summary.spans_total ? 'positive' : 'info',
      message: `Processed ${data.manifest.summary.items_total} item(s), redacted ${data.manifest.summary.spans_total} span(s).`
    })
    loadPreview(data)
  } catch (error) {
    $q.notify({ type: 'negative', message: error.message })
  } finally {
    loading.value = false
  }
}

watch(files, (value) => {
  if (!value || !value.length) previewFile.value = null
})
</script>

<style scoped>
.uploader-box {
  max-height: 340px;
  overflow: hidden;
}
.output-btn {
  max-width: 260px;
  text-transform: none;
}
.output-btn :deep(.q-btn__content) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: block;
}
.span-table-scroll {
  max-height: 320px;
  overflow: auto;
}
</style>
