<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { onScopeDispose, shallowRef, watch } from "vue";
import { answerHtml } from "./answer-html";

const { text, format } = defineProps<{ text: string; format?: string }>();
const blocks = shallowRef(answerHtml(text, format));
// Words arrive faster than they can be drawn.
let timer: ReturnType<typeof setTimeout> | undefined;
watch(() => text, () => {
  timer ??= setTimeout(() => {
    timer = undefined;
    blocks.value = answerHtml(text, format);
  }, 80);
});
onScopeDispose(() => clearTimeout(timer));
</script>

<template><div v-for="(block, index) in blocks" :key="index" v-html="block" /></template>
