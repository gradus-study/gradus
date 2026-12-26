<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
<script setup lang="ts">
import { onScopeDispose, ref } from "vue";
import BookPage from "./BookPage.vue";
import BookPdf from "./BookPdf.vue";
import { follow } from "./follow";
import { closedBook } from "./words";
import { openBook } from "../../core/reading/open-book";

const { id, at } = defineProps<{ id: string; at?: number }>();
const emit = defineEmits<{ ask: [passage: string] }>();
const reading = openBook({ bookId: id, page: at });
onScopeDispose(reading.close);
const book = follow(reading.state);
const outline = follow(reading.outline);
const isImage = ref(false);
const isPdf = ref(false);
</script>

<template>
  <aside aria-label="书">
    <h2>{{ book.title }}</h2>
    <p v-if="book.is === 'opening'">正在打开…</p>
    <p v-else-if="book.is === 'unavailable'" role="alert">
      {{ closedBook[book.why] }}
      <button v-if="book.canRetry" @click="reading.retry()">重试</button>
      <a v-if="book.downloadUrl" :href="book.downloadUrl" download>下载</a>
    </p>
    <template v-else>
      <p>
        <button :disabled="book.page === 1" @click="reading.goTo(book.page - 1)">上一页</button>
        <span data-page>{{ book.page }} / {{ book.pageCount ?? "?" }}</span>
        <button :disabled="book.page === book.pageCount" @click="reading.goTo(book.page + 1)">下一页</button>
        <button v-if="book.file?.kind === 'pdf'" @click="isPdf = !isPdf">{{ isPdf ? "不看原书" : "看原书" }}</button>
        <button v-if="book.views.length > 1 && !isPdf" @click="isImage = !isImage">{{ isImage ? "看文字" : "看图片" }}</button>
      </p>
      <details>
        <summary>目录</summary>
        <button v-if="outline.is === 'failed'" @click="reading.retryOutline()">重试</button>
        <p v-else-if="outline.is !== 'ready'">{{ outline.is === "none" ? "没有目录。" : "正在取目录…" }}</p>
        <template v-for="chapter in outline.is === 'ready' ? outline.chapters : []" :key="chapter.title">
          <button :disabled="!chapter.page" @click="reading.goTo(chapter.page!)">{{ chapter.title }}</button><br>
        </template>
      </details>
      <BookPdf v-if="isPdf && book.file?.kind === 'pdf'" :url="book.file.url" :has-opening-index="book.file.hasOpeningIndex" :page="book.page" :reading="reading"
        @ask="(passage) => emit('ask', passage)" />
      <BookPage v-else :key="book.page" :page="reading.page(book.page)" :is-image="isImage || !book.views.includes('text')"
        @again="reading.retryPage(book.page)" @ask="(passage) => emit('ask', passage)" />
    </template>
  </aside>
</template>
