<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { onScopeDispose, ref } from "vue";
import { follow } from "./follow";
import { bookStates, notLoaded } from "./words";
import { onPageAccountLeft } from "../../core/account/recovery-principal";
import { FindError, type Found, type Library } from "../../core/library/library";

const { library } = defineProps<{ library: Library }>();
const emit = defineEmits<{ open: [bookId: string] }>();
const shelf = follow(library.shelf);
const words = ref("");
const found = ref<Found | null>(null);
const failed = ref<FindError["why"] | null>(null);
async function find() {
  failed.value = null;
  try {
    const answer = await library.find(words.value);
    found.value = words.value.trim() ? answer : null;
  } catch (error) {
    // Else another search has taken its place.
    if (error instanceof FindError) failed.value = error.why;
  }
}
onScopeDispose(onPageAccountLeft(() => {
  words.value = "";
  found.value = failed.value = null;
}));
const groups = () => found.value ? [{ name: "找到的书", books: found.value.books }]
  : [{ name: "我的", books: shelf.value.mine }, { name: "公共的", books: shelf.value.shared }];
const unread = () => (found.value ?? shelf.value).unreadLibraries;
</script>

<template>
  <section aria-label="书架">
    <form @submit.prevent="find"><input v-model="words" aria-label="找书" placeholder="书名、作者"><button>找</button></form>
    <p v-if="failed" role="alert">{{ notLoaded[failed] }} <button @click="find">重试</button></p>
    <p v-if="shelf.problem" role="alert">
      {{ notLoaded[shelf.problem] }}<template v-if="shelf.isOld">下面是之前的列表。</template>
      <button @click="library.refresh()">重试</button>
    </p>
    <p v-if="unread().length" class="quiet">这些资料库现在读不到：{{ unread().join("、") }}</p>
    <template v-if="!found && shelf.recent.length">
      <h3>最近在读</h3>
      <button v-for="one in shelf.recent" :key="one.id" data-recent @click="emit('open', one.id)">{{ one.title }}</button>
    </template>
    <template v-for="group in groups()" :key="group.name">
      <h3 v-if="group.books.length">{{ group.name }}</h3>
      <button v-for="one in group.books" :key="one.id" data-book :title="one.authors.join('、')" @click="emit('open', one.id)">
        {{ one.title }}<span class="quiet">{{ bookStates[one.reading] }}</span>
      </button>
    </template>
    <p v-if="found" class="quiet">
      {{ found.hasMore ? "还有更多，再写具体一点。" : found.books.length || unread().length ? "" : "没有找到。" }}
      <button @click="found = null">回到书架</button>
    </p>
    <template v-else>
      <p v-if="shelf.comingBooks" class="quiet">还有 {{ shelf.comingBooks }} 本正在处理。</p>
      <p v-else-if="shelf.isLoaded && !shelf.mine.length && !shelf.shared.length && !unread().length">还没有书。</p>
      <p class="quiet">
        <template v-if="shelf.isLoading">正在取书…</template>
        <button v-if="shelf.hasMore" @click="library.loadMore()">更多</button>
        <button @click="library.refresh()">刷新</button>
      </p>
    </template>
  </section>
</template>
