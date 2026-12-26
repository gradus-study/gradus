<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { onMounted, onScopeDispose, ref, shallowRef, watch } from "vue";
import "../../page-view/page-view.css";
import type { Reading } from "../../core/reading/open-book";
import { showPdf, type PdfState, type PdfView, type Selection } from "../../page-view/pdf-view";

const { url, hasOpeningIndex, page, reading } = defineProps<{ url: string; hasOpeningIndex: boolean; page: number; reading: Reading }>();
const emit = defineEmits<{ ask: [passage: string] }>();
const box = ref<HTMLElement>();
const pdf = shallowRef<PdfState>();
const chosen = shallowRef<Selection | null>(null);
let view: PdfView | undefined;

/** The image from the server, as soon as its address is known. */
function pageImage(number: number): Promise<string | null> {
  return new Promise((resolve) => {
    const content = reading.page(number);
    const stop = content.subscribe(() => {
      const { imageUrl, text } = content.get();
      if (!imageUrl && text === "loading") return;
      resolve(imageUrl);
      queueMicrotask(stop);
    });
    if (content.get().imageUrl) {
      resolve(content.get().imageUrl);
      stop();
    }
  });
}
onMounted(() => {
  const shown = view = showPdf(box.value!, { url, hasOpeningIndex, page, pageImage, failedText: "这一页画不出来。" });
  pdf.value = shown.state.get();
  shown.state.subscribe(() => {
    const now = pdf.value = shown.state.get();
    if (now.is === "ready") reading.goTo(now.page);
  });
  shown.selection.subscribe(() => void (chosen.value = shown.selection.get()));
});
onScopeDispose(() => view?.destroy());
watch(() => page, (now) => {
  if (now !== view?.state.get().page) view?.goTo(now);
});
const zoom = (by: number) => view?.zoomTo((pdf.value?.zoom ?? 1) + by);
const percent = (share: number) => Math.round(share * 100);
</script>

<template>
  <p v-if="pdf">
    <button @click="zoom(-0.25)">缩小</button>
    <span data-zoom>{{ percent(pdf.zoom) }}%</span>
    <button @click="zoom(0.25)">放大</button>
    <button @click="view!.selectArea(!pdf.isSelectingArea)">{{ pdf.isSelectingArea ? "不框了" : "框图" }}</button>
    <!-- Pressing the button must not take the selection away first. -->
    <button :disabled="!chosen?.text" @pointerdown.prevent @click="emit('ask', chosen!.text!)">就这段提问</button>
  </p>
  <p v-if="pdf?.is === 'loading'" class="quiet">正在打开原书…</p>
  <p v-if="pdf?.is === 'failed'" role="alert">原书打不开。<button @click="view!.retry()">重试</button></p>
  <p v-if="pdf?.is === 'ready' && pdf.pageIs === 'failed'" role="alert">原书的第 {{ pdf.page }} 页没有画出来。<button @click="view!.retry()">重试</button></p>
  <p v-if="pdf?.canSelectText === false" class="quiet">这一页是扫描的，选不了文字，可以框图。</p>
  <p v-if="chosen" data-chosen class="quiet">
    第 {{ chosen.page }} 页，{{ chosen.text ? `选了 ${chosen.text.length} 个字` :
      `框了 ${percent(chosen.rects[0].x0)},${percent(chosen.rects[0].y0)} 到 ${percent(chosen.rects[0].x1)},${percent(chosen.rects[0].y1)}` }}
  </p>
  <div ref="box" class="pdf" data-pdf tabindex="0" aria-label="原书" />
</template>

<style>
.pdf { height: 70vh; padding: 16px 0; background: #eee; }
</style>
