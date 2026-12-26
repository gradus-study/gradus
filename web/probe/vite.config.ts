// MIT-licensed project file (not derived from DeepTutor sources).
// The page is served as if the server under PROBE_SERVER had done so. See README.md.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

const { PROBE_SERVER = "https://127.0.0.1:13443", PROBE_CERT, PROBE_KEY } = process.env;
const toServer = {
  target: PROBE_SERVER, secure: false, changeOrigin: true, ws: true,
  headers: { origin: PROBE_SERVER },
};

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("..", import.meta.url)) },
    // What core/ and page-view/ use comes from the packages of this page.
    dedupe: ["katex", "pdfjs-dist", "remark-directive", "remark-gfm", "remark-math", "remark-parse", "unified"],
  },
  server: {
    fs: { allow: [".", "../core", "../contracts", "../page-view"] },
    // The sign-in cookie is only sent over https.
    https: PROBE_CERT && PROBE_KEY
      ? { cert: readFileSync(PROBE_CERT), key: readFileSync(PROBE_KEY) } : undefined,
    proxy: { "/api": toServer, "/files": toServer, "/pdfjs": toServer, "/ws": toServer },
  },
});
