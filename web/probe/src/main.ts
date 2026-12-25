// MIT-licensed project file (not derived from DeepTutor sources).
import "katex/dist/katex.min.css";
import { createApp } from "vue";
import App from "./App.vue";
import { checkAccount } from "../../core/account/account";

// Without an account the browser is sent here, and this page has no way to sign in.
if (location.pathname === "/login") document.body.append("还没有登录。请先在服务器自己的页面登录。");
else {
  checkAccount().then(
    () => createApp(App).mount("#app"),
    () => document.body.append("连不上服务器，请刷新重试。"),
  );
}
