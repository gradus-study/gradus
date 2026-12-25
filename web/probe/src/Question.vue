<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { ref, watch } from "vue";
import type { Conversation } from "../../core/turn/conversation";
import type { Message } from "../../core/turn/messages";

const { talk, message, draft } = defineProps<{
  talk: Conversation; message: Message; draft?: string;
}>();
/** Null while it is not being reworded. */
const words = ref<string | null>(null);
watch(() => draft, (kept) => void (words.value = kept ?? words.value), { immediate: true });

async function save() {
  if (await talk.editQuestion(message.key, words.value ?? "")) words.value = null;
}
function cancel() {
  words.value = null;
  if (draft !== undefined) talk.forgetEdit();
}
</script>

<template>
  <form v-if="words !== null" @submit.prevent="save">
    <textarea v-model="words" rows="2" aria-label="改问题" />
    <button>发出</button> <button type="button" @click="cancel">取消</button>
  </form>
  <template v-else>
    {{ message.text }} <button @click="words = message.text">改</button>
    <button @click="talk.deleteQuestion(message.key)">删</button>
  </template>
  <span v-if="message.versions" class="quiet">
    <button :disabled="message.versions.previous === null" @click="talk.showVersion(message.versions.previous!)">上一版</button>
    {{ message.versions.index }}/{{ message.versions.total }}
    <button :disabled="message.versions.next === null" @click="talk.showVersion(message.versions.next!)">下一版</button>
  </span>
</template>
