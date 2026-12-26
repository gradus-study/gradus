<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { onScopeDispose, ref, watchPostEffect } from "vue";
import { follow } from "./follow";
import { pageTexts } from "./words";
import type { PageContent } from "../../core/reading/open-book";
import { drawFormulas, selectedPassage } from "../../core/reading/page-text";
import type { Readable } from "../../core/store";

const { page, isImage } = defineProps<{ page: Readable<PageContent>; isImage: boolean }>();
const emit = defineEmits<{ ask: [passage: string]; again: [] }>();
const content = follow(page);
const words = ref<HTMLElement>();
const passage = ref<string | null>(null);
watchPostEffect(() => void (words.value && content.value && drawFormulas(words.value)));
const look = () => void (passage.value = words.value ? selectedPassage(words.value) : null);
document.addEventListener("selectionchange", look);
onScopeDispose(() => document.removeEventListener("selectionchange", look));
</script>

<template>
  <!-- Pressing the button must not take the selection away first. -->
  <p><button :disabled="!passage" @pointerdown.prevent @click="emit('ask', passage!)">就这段提问</button></p>
  <template v-if="typeof content.text === 'object' && !isImage">
    <p v-if="content.text.isUnsure" class="quiet">这一页可能认错了字，请对照图片。</p>
    <div ref="words" data-words>
      <div v-for="block in content.text.blocks" :key="block.id" v-html="block.html" />
    </div>
  </template>
  <template v-else>
    <p v-if="typeof content.text === 'string'" class="quiet">{{ pageTexts[content.text] }}
      <button v-if="content.text === 'failed'" @click="emit('again')">重试</button></p>
    <img v-if="content.imageUrl" :src="content.imageUrl" alt="这一页的图片">
  </template>
</template>
