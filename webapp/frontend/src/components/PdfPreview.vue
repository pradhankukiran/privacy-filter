<template>
  <div v-if="pages.length" class="pdf-preview">
    <div v-for="(page, idx) in pages" :key="page.key" class="pdf-page-wrap">
      <div class="text-caption text-grey-7 q-mb-xs">Page {{ page.page }}</div>
      <div
        class="pdf-page"
        :style="{ width: page.width + 'px', height: page.height + 'px' }"
      >
        <canvas :ref="(el) => setCanvas(el, idx)"></canvas>
        <div class="pdf-overlay">
          <div
            v-for="(box, bi) in boxesFor(page.page)"
            :key="bi"
            class="pdf-highlight"
            :style="{
              left: box.x * 100 + '%',
              top: box.y * 100 + '%',
              width: box.w * 100 + '%',
              height: box.h * 100 + '%',
              backgroundColor: box.color + '40',
              borderColor: box.color
            }"
            :title="`${box.label}: ${box.text}`"
          ></div>
        </div>
      </div>
    </div>
  </div>
  <div v-else-if="loading" class="q-pa-md text-center">
    <q-spinner color="primary" size="2em" />
    <div class="text-caption text-grey-7 q-mt-sm">Rendering preview...</div>
  </div>
  <div v-else-if="error" class="text-negative">{{ error }}</div>
</template>

<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { getDocument, GlobalWorkerOptions } from 'pdfjs-dist'
import pdfWorker from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { labelHex } from '../labels'

GlobalWorkerOptions.workerSrc = pdfWorker

const props = defineProps({
  file: { type: Object, default: null },
  spans: { type: Array, default: () => [] }
})

const pages = ref([])
const loading = ref(false)
const error = ref('')
const canvasRefs = ref([])

let token = 0
let loadingTask = null
let renderTasks = []

function setCanvas(el, idx) {
  canvasRefs.value[idx] = el
}

function boxesFor(pageNumber) {
  const result = []
  for (const span of props.spans) {
    if (span.page !== pageNumber) continue
    for (const box of span.boxes || []) {
      result.push({
        ...box,
        label: span.label,
        text: span.text,
        color: labelHex(span.label)
      })
    }
  }
  return result
}

function cleanup() {
  for (const task of renderTasks) {
    try {
      task.cancel()
    } catch {
      // ignore
    }
  }
  renderTasks = []
  if (loadingTask) {
    try {
      loadingTask.destroy()
    } catch {
      // ignore
    }
    loadingTask = null
  }
  pages.value = []
  canvasRefs.value = []
}

async function load() {
  const myToken = ++token
  cleanup()
  error.value = ''
  if (!props.file) {
    loading.value = false
    return
  }

  loading.value = true
  try {
    const data = await props.file.arrayBuffer()
    if (myToken !== token) return

    const task = getDocument({ data: new Uint8Array(data) })
    loadingTask = task
    const pdf = await task.promise
    if (myToken !== token) return

    const meta = []
    for (let p = 1; p <= pdf.numPages; p++) {
      const pdfPage = await pdf.getPage(p)
      if (myToken !== token) return
      const base = pdfPage.getViewport({ scale: 1 })
      const scale = Math.min(900 / base.width, 2)
      const viewport = pdfPage.getViewport({ scale })
      meta.push({
        key: `${myToken}-${p}`,
        page: p,
        pdfPage,
        viewport,
        width: Math.round(viewport.width),
        height: Math.round(viewport.height)
      })
    }

    pages.value = meta.map(({ key, page, width, height }) => ({
      key,
      page,
      width,
      height
    }))
    await nextTick()
    if (myToken !== token) return

    for (let i = 0; i < meta.length; i++) {
      const canvas = canvasRefs.value[i]
      if (!canvas) continue
      const { pdfPage, viewport } = meta[i]
      canvas.width = Math.round(viewport.width)
      canvas.height = Math.round(viewport.height)
      const context = canvas.getContext('2d')
      const renderTask = pdfPage.render({ canvasContext: context, viewport })
      renderTasks.push(renderTask)
      await renderTask.promise
      if (myToken !== token) return
    }
  } catch (err) {
    if (myToken !== token) return
    const name = err?.name || ''
    if (name === 'RenderingCancelledException') return
    error.value = `Preview failed: ${err?.message || err}`
  } finally {
    if (myToken === token) loading.value = false
  }
}

watch(() => props.file, load, { immediate: true })

onBeforeUnmount(() => {
  token++
  cleanup()
})
</script>

<style scoped>
.pdf-preview {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 18px;
  max-height: 68vh;
  overflow: auto;
  padding: 14px;
  background: #e9ecf4;
  border-radius: 10px;
}
body.body--dark .pdf-preview {
  background: #232735;
}
.pdf-page-wrap {
  max-width: 100%;
}
.pdf-page {
  position: relative;
  max-width: 100%;
  background: white;
  box-shadow: 0 3px 14px rgba(15, 23, 42, 0.18);
  border-radius: 3px;
  overflow: hidden;
}
.pdf-page canvas {
  display: block;
  width: 100%;
  height: 100%;
}
.pdf-overlay {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.pdf-highlight {
  position: absolute;
  border: 1.5px solid;
  border-radius: 2px;
  pointer-events: auto;
  box-sizing: border-box;
}
</style>
