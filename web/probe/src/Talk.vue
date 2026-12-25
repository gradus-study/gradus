<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { ref, watch } from "vue";
import AnswerText from "./AnswerText.vue";
import Question from "./Question.vue";
import TutorAsks from "./TutorAsks.vue";
import { follow } from "./follow";
import { phases, states } from "./words";
import type { MessageAttachment } from "../../core/turn/attachments";
import type { Conversation } from "../../core/turn/conversation";

const { talk } = defineProps<{ talk: Conversation }>();
const emit = defineEmits<{ saved: [id: string]; again: [id: string] }>();
const messages = follow(talk.messages);
const status = follow(talk.status);
const settings = follow(talk.settings);
const text = ref("");
const files = ref<MessageAttachment[]>([]);

let isSending = false;
async function send() {
  // The words stay in the box until they are on screen.
  if (isSending) return;
  isSending = true;
  const sent = { text: text.value, files: files.value };
  const taken = await talk.ask(sent).finally(() => void (isSending = false));
  // What was added while this was on its way is still to be sent.
  if (taken.text && text.value.startsWith(sent.text)) {
    text.value = text.value.slice(sent.text.length).trimStart();
  }
  if (taken.files) files.value = files.value.filter((file) => !sent.files.includes(file));
}
/** Enter can also choose a word while typing Chinese. */
function onEnter(event: KeyboardEvent) {
  if (event.isComposing) return;
  event.preventDefault();
  void send();
}
watch(() => status.value.returned, (back) => {
  if (!back) return;
  text.value = [text.value, back.text].filter(Boolean).join("\n\n");
  files.value = [...files.value, ...back.files];
  talk.tookReturned();
}, { immediate: true });
watch(() => status.value.id, (id, before) => {
  if (id && !before) emit("saved", id);
});
</script>

<template>
  <h1>{{ status.title }}</h1>
  <article v-for="message in messages" :key="message.key" :class="message.from">
    <Question v-if="message.from === 'student'" :talk="talk" :message="message"
      :draft="status.unsentEdit?.key === message.key ? status.unsentEdit.text : undefined" />
    <template v-for="part in message.parts" v-else :key="part.key">
      <AnswerText v-if="part.kind === 'text'" :text="part.text" :format="part.format" />
      <TutorAsks v-else-if="part.kind === 'question'" :card="part.card"
        :reply="(answers) => talk.replyToTutor(part.card, answers)" />
      <p v-else-if="part.kind === 'added'" class="student">{{ part.texts.join("\n") }}</p>
      <p v-else-if="part.kind === 'steps'" class="quiet">（查找和思考）</p>
    </template>
    <p v-if="states[message.state]" class="quiet">
      {{ states[message.state] }} {{ message.problem }}
      <template v-if="message.state === 'unsent'">
        <button @click="talk.sendUnsent(message.key)">重试</button>
        <button @click="talk.discardUnsent(message.key)">不要了</button>
      </template>
    </p>
  </article>

  <p class="quiet" data-phase>
    {{ phases[status.phase] }}<template v-if="status.isOtherVersionRunning">另一版正在写。</template>
    <button v-if="status.phase === 'unavailable' && status.id" @click="emit('again', status.id)">再试一次</button>
  </p>
  <p v-for="one in status.waiting" :key="one.id" class="quiet">
    排队：{{ one.text }}{{ one.state === "questionGone" ? "（发不出去了）" : "" }}
    <button @click="talk.takeBack(one.id)">收回</button>
  </p>
  <button v-if="status.canAnswerAgain" @click="talk.answerAgain()">重新回答</button>
  <button v-if="['sending', 'answering', 'waitingForStudent'].includes(status.phase)" @click="talk.stop()">停止</button>
  <p v-if="status.rewording" class="quiet">
    这句会替换：{{ messages.find(({ key }) => key === status.rewording)?.text }}
    <button @click="talk.forgetEdit()">不改了</button>
  </p>
  <p v-if="files.length" class="quiet">
    附件：{{ files.map(({ filename }) => filename).join("、") }} <button @click="files = []">去掉</button>
  </p>
  <form @submit.prevent="send">
    <textarea v-model="text" rows="3" aria-label="输入框" @keydown.enter.exact="onEnter" />
    <label><input type="checkbox" :checked="settings.webSearch"
      @change="talk.change({ webSearch: !settings.webSearch })" /> 联网搜索</label>
    <button>发送</button>
  </form>
</template>
