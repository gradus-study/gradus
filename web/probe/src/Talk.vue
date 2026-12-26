<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { watch } from "vue";
import AnswerText from "./AnswerText.vue";
import Question from "./Question.vue";
import TutorAsks from "./TutorAsks.vue";
import { follow } from "./follow";
import { failures, phases, states } from "./words";
import type { SentFile } from "../../core/library/library";
import type { Conversation } from "../../core/turn/conversation";

const { talk } = defineProps<{ talk: Conversation }>();
const emit = defineEmits<{ saved: [id: string]; again: [id: string]; keep: [file: SentFile] }>();
const messages = follow(talk.messages);
const status = follow(talk.status);
const settings = follow(talk.settings);
const { composer } = talk;
const box = follow(composer.state);
/** Enter can also choose a word while typing Chinese. */
function onEnter(event: KeyboardEvent) {
  if (event.isComposing) return;
  event.preventDefault();
  void composer.send();
}
function add(event: Event) {
  const input = event.target as HTMLInputElement;
  composer.addFiles([...input.files ?? []]);
  input.value = "";
}
watch(() => status.value.id, (id, before) => {
  if (id && !before) emit("saved", id);
});
</script>

<template>
  <h1>{{ status.title }}</h1>
  <article v-for="message in messages" :key="message.key" :class="message.from">
    <Question v-if="message.from === 'student'" :talk="talk" :message="message"
      @keep="(attachmentId) => status.id && emit('keep', { sessionId: status.id, attachmentId })" />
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
  <p v-if="box.rewording" class="quiet" data-rewording>
    正在改：{{ messages.find(({ key }) => key === box.rewording)?.text ?? "不在这里显示的问题，现在不能发" }}
    <button @click="composer.stopRewording()">不改了</button>
  </p>
  <p v-for="one in box.items" :key="one.id" class="quiet" data-item>
    {{ one.kind === "quote" ? `“${one.text}”` : one.name }}
    <template v-if="one.state.is === 'preparing'">正在处理</template>
    <template v-else-if="one.state.is === 'uploading'">{{ one.state.percent }}%</template>
    <template v-else-if="one.state.is === 'failed'">{{ failures[one.state.code] }}
      <button v-if="one.state.canRetry" @click="composer.retry(one.id)">重传</button></template>
    <button @click="composer.remove(one.id)">去掉</button>
  </p>
  <form @submit.prevent="composer.send()">
    <textarea :value="box.text" rows="3" aria-label="输入框" @keydown.enter.exact="onEnter"
      @input="composer.write(($event.target as HTMLTextAreaElement).value)" />
    <p v-if="!box.isKept" class="quiet">浏览器存不下这段草稿，刷新会丢。</p>
    <input type="file" multiple aria-label="加文件" @change="add" />
    <label><input type="checkbox" :checked="settings.webSearch"
      @change="talk.change({ webSearch: !settings.webSearch })" /> 联网搜索</label>
    <button v-if="box.sending === 'files'" type="button" @click="composer.cancelSend()">等附件传完，点这里取消</button>
    <button v-else :disabled="!box.canSend">发送</button>
  </form>
</template>
