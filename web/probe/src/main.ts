// MIT-licensed project file (not derived from DeepTutor sources).
import "katex/dist/katex.min.css";
import { createApp } from "vue";
import App from "./App.vue";
import { checkAccount } from "../../core/account/account";

checkAccount().then(
  () => createApp(App).mount("#app"),
  () => document.body.append("连不上服务器，请刷新重试。"),
);
