<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { onScopeDispose, ref, shallowRef } from "vue";
import Book from "./Book.vue";
import Shelf from "./Shelf.vue";
import Talk from "./Talk.vue";
import { follow } from "./follow";
import { notices, notKept, problems } from "./words";
import { listConversations, type ConversationSummary } from "../../core/conversations/list";
import { createLibrary, type SentFile } from "../../core/library/library";
import { createChat } from "../../core/turn/chat";

/** `?book=<id>&page=<number>` opens a book beside the conversation. */
const asked = new URLSearchParams(location.search);
const book = ref(asked.get("book"));
const bookPage = ref(Number(asked.get("page")) || undefined);
const here = () => location.pathname + (book.value ? location.search : "");
const library = createLibrary();
onScopeDispose(library.close);
const saved = ref<ConversationSummary[]>([]);
const told = ref("");
const refresh = () => listConversations().then((all) => void (saved.value = all), () => {});
const chat = createChat({
  language: () => "zh",
  onProblem: (problem) => void (told.value = problems[problem.code] +
    ("message" in problem ? problem.message : "missing" in problem ? problem.missing.join("、") : "")),
  onNotice({ code }) {
    if (notices[code]) told.value = notices[code];
    if (code === "accountChanged") {
      book.value = null;
      show("");
    }
    void refresh();
  },
});
onScopeDispose(chat.begin());
const answering = follow(chat.answering);

const atStart = location.hash.slice(1);
const talk = shallowRef(atStart ? chat.open(atStart) : chat.start());
function show(id: string) {
  talk.value = id ? chat.open(id) : chat.start();
  history.pushState(null, "", here() + (id && `#${id}`));
}
function openFromShelf(id: string) {
  book.value = id;
  bookPage.value = undefined;
  history.pushState(null, "", `?book=${id}${location.hash}`);
}
async function keep(file: SentFile) {
  // It is given up when the account changes, and the next one need not hear of it.
  const kept = await library.keep(file).catch(() => null);
  if (!kept) return;
  told.value = "bookId" in kept ? "已经存进书架。" : notKept[kept.problem];
}
/** A new conversation has got its id. */
function saveAddress(id: string) {
  history.replaceState(null, "", `#${id}`);
  void refresh();
}
const goBack = () => {
  const id = location.hash.slice(1);
  talk.value = id ? chat.open(id) : chat.start();
};
addEventListener("popstate", goBack);
onScopeDispose(() => removeEventListener("popstate", goBack));
void refresh();
</script>

<template>
  <nav>
    <button @click="show('')">新对话</button>
    <a v-for="one in saved" :key="one.id" :href="`#${one.id}`" @click.prevent="show(one.id)">
      {{ one.title }}<span v-if="answering.has(one.id)">（正在回答）</span>
    </a>
    <Shelf :library="library" @open="openFromShelf" />
  </nav>
  <main>
    <p v-if="told" role="alert">{{ told }} <button @click="told = ''">知道了</button></p>
    <Talk :key="talk.key" :talk="talk" @saved="saveAddress" @keep="keep" @again="(id) => chat.open(id)" />
  </main>
  <Book v-if="book" :key="book" :id="book" :at="bookPage" @ask="(passage) => talk.composer.quote(passage)" />
</template>

<style>
body { margin: 0; font: 16px/1.7 "PingFang SC", "Noto Sans CJK SC", system-ui, sans-serif; }
#app { display: grid; grid-template-columns: 15rem minmax(0, 1fr); height: 100vh; }
nav { overflow: auto; padding: 1rem; border-right: 1px solid #ddd; }
nav a, nav [data-book], nav [data-recent] { display: block; max-width: 100%; overflow: hidden; padding: .3rem 0; white-space: nowrap; text-overflow: ellipsis; }
main { overflow: auto; padding: 1rem 2rem; }
aside { overflow: auto; padding: 1rem; border-left: 1px solid #ddd; }
aside > img { max-width: 100%; }
#app:has(> aside) { grid-template-columns: 12rem minmax(0, 1fr) minmax(0, 1fr); }
nav input { width: 8rem; }
textarea { box-sizing: border-box; width: 100%; font: inherit; }
button { font: inherit; font-size: .9em; }
.student { margin-top: 1.5rem; padding: .5rem 1rem; background: #f3f3f3; }
.quiet { color: #666; font-size: .9em; }
[role="alert"] { padding: .5rem 1rem; background: #fff3d6; }
@media (max-width: 700px) {
  #app { grid-template: 8rem minmax(0, 1fr) / minmax(0, 1fr); }
  #app:has(> aside) { grid-template: 6rem minmax(0, 1fr) minmax(0, 1fr) / minmax(0, 1fr); }
  nav { border: 0; border-bottom: 1px solid #ddd; }
  main { padding: 1rem; }
}
</style>
