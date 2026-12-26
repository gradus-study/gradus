# 最小对话页

一个很小的 Vue 页面，只用 `../core/` 就能完成对话：打开、提问、流式回答、停止、改问题、切换版本、回答导师的反问、重试。网址里写 `?book=<书的编号>&page=<页>`，旁边就打开这本书，可以选一段文字放进输入框。它用来在真实浏览器和服务器上检查核心层，不是新界面，不进镜像和发布。

脚本只能引用 `../core/`、自己的文件和 `package.json` 里的包，`tests/probe-imports.test.ts` 会检查。页面里不写接口地址、不判断事件类型，也不自己存草稿或重试；缺什么，补到 `core/`。

## 启动

```bash
npm ci
PROBE_SERVER=https://127.0.0.1:13443 PROBE_CERT=cert.pem PROBE_KEY=key.pem npm run dev
```

- `PROBE_SERVER` 是已在运行的 Gradus 网页地址，登录、接口和对话连接都转给它。
- 登录后的 cookie 只在 https 下发送，所以要给一份本机证书，自签的就行；证书不放进仓库。
- 页面和服务器要用同一个主机名（端口可以不同）。先在服务器自己的页面登录，再打开这个页面。

`npm run build` 会先检查类型。
