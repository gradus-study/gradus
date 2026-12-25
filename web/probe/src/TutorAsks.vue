<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { ref } from "vue";
import type { AskUserAnswer } from "../../core/turn/ask-user-card";
import type { TutorQuestion } from "../../core/turn/messages";

const { card, reply } = defineProps<{
  card: TutorQuestion; reply: (answers: AskUserAnswer[]) => Promise<unknown>;
}>();
/** The options chosen for each question, and what was written to it. */
const chosen = ref<Record<string, string[]>>(
  Object.fromEntries(card.questions.map(({ id }) => [id, []])),
);
const written = ref<Record<string, string>>({});
const submit = () => reply(card.questions.map(({ id }) => ({
  questionId: id, text: [...(chosen.value[id] ?? []), written.value[id]].filter(Boolean).join(", "),
})));
</script>

<template>
  <form class="student" @submit.prevent="submit">
    <p>{{ card.intro }}</p>
    <fieldset v-for="question in card.questions" :key="question.id" :disabled="card.state !== 'open'">
      <legend>{{ question.prompt }}</legend>
      <label v-for="option in question.options" :key="option.label" :title="option.description ?? ''">
        <input v-if="question.multi_select" v-model="chosen[question.id]" type="checkbox" :value="option.label" />
        <input v-else type="radio" :name="question.id" @change="chosen[question.id] = [option.label]" />
        {{ option.label }}
      </label>
      <input v-if="question.allow_free_text" v-model="written[question.id]" :placeholder="question.placeholder ?? '自己写'" />
      <p v-if="card.state === 'answered'">已回答：{{ card.answers.find(({ questionId }) => questionId === question.id)?.text }}</p>
    </fieldset>
    <button v-if="card.state === 'open'">回答</button>
    <p v-if="card.state === 'over'" class="quiet">这个问题已经结束了。</p>
  </form>
</template>
