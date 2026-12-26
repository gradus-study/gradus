<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import type { Conversation } from "../../core/turn/conversation";
import type { Message } from "../../core/turn/messages";

defineProps<{ talk: Conversation; message: Message }>();
const emit = defineEmits<{ keep: [fileId: string] }>();
</script>

<template>
  {{ message.text }}
  <span v-for="file in message.files" :key="file.id ?? file.filename" class="quiet">
    ［{{ file.filename }}］<button v-if="file.id && message.id" @click="emit('keep', file.id)">存进书架</button>
  </span>
  <button v-if="message.id" @click="talk.composer.reword(message.key)">改</button>
  <button @click="talk.deleteQuestion(message.key)">删</button>
  <span v-if="message.versions" class="quiet">
    <button :disabled="message.versions.previous === null" @click="talk.showVersion(message.versions.previous!)">上一版</button>
    {{ message.versions.index }}/{{ message.versions.total }}
    <button :disabled="message.versions.next === null" @click="talk.showVersion(message.versions.next!)">下一版</button>
  </span>
</template>
