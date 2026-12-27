# 用户界面

学生看到和点的都在这里。界面照着别的块给的数据显示，不做教学判断。

规则见 [ui.md](../docs/rules/ui.md)，怎么设计见[设计规范](../docs/design-guidelines.md)。动手前两份都读。

## 1. 管什么，不管什么

- 管 `web/` 下的页面和交互。学习模式的界面主要在 `features/ui-layout/tm/`，输入框和题卡在 `components/chat/home/`。
- 掌握度分几档、有哪些学科，由学务给。回答的排版、公式和引用编号，由讲解定。判分归学务，书和题归证据。
- 页面缺一个判断时，请管它的那一块在接口里给出来，不在前端补规则。
- `web/contracts/` 里的类型从后端生成，字段的意思由提供的那一块定。

现在还有几处没做到，不要照着写：`features/ui-layout/tm/learning/my-learning.ts` 自己把掌握度换算成档位；手写的接口代码还没有删完。

## 2. 入口

| 位置 | 用途 |
|---|---|
| `app/` | 页面和网址；`app/api/` 只转发，不写业务 |
| `features/ui-layout/types.ts` 的 `UiLayoutSlots` | 布局能换哪些部分；`tm/index.ts` 的 `tmSlots` 是现在用的一套 |
| `core/` | 和后端通信、浏览器存储、账号标识、对话连接、一轮对话的状态、输入框：附件、上传、草稿和发送（`core/composer/`）、打开和阅读一本书（`core/reading/open-book.ts`）、书架和找书（`core/library/library.ts`）、把回答变成能显示的结构。普通的 TypeScript，新旧界面共用 |
| `page-view/` | 显示一本 PDF：翻页、缩放、选文字、框图。普通的 TypeScript，新旧界面共用，入口是 `pdf-view.ts` 的 `showPdf`；界面还要引入 `page-view.css`，颜色用里面列的变量改 |
| `probe/` | 只用 `core/` 和 `page-view/` 的最小 Vue 对话页，用来在真实服务器上检查它们，不进镜像，见 [README](probe/README.md) |
| `contracts/generated/api.ts` | 后端 HTTP 接口的类型 |
| `contracts/generated/turn-protocol.ts`、`contracts/parse/` | 对话 WebSocket 的类型和解析，协议见 [browser-turn-protocol.md](../contracts/browser-turn-protocol.md) |
| `core/answer/` | 显示回答、公式和出处，见 [README](core/answer/README.md)；格式见 [presentation-contract.md](../tutor/docs/specs/presentation-contract.md) |

## 3. 容易踩的坑

- **颜色、间距和字体只用令牌，** 在 `app/themes/tokens.css`。Apple 的字体只能在字体栈里写苹方，不能分发它的字体文件。
- **品牌在所有语言里都写 Gradus，** 不翻译。其他界面文字都走 i18next，中、英、日三份一起改。
- **主题只存在浏览器里，** 不跟账号走。
- **课程、路径、主题、模块不是一回事。** `tm_mastery` 和 `mastery_path` 是两种能力，不要用别名盖住差别。
- **学科只显示大类。** 细分学科由后端判断，前端不另存一份学科表。
- **回答边生成边显示时，只重算最后一块。** 前面写完的块有缓存，改渲染时不要让它们跟着重算。
- **`/chat` 有体积上限。** 超了先改成按需加载；要调高上限，在 PR 里附实测数字。
- **从阅读器复制或保存图片，一律转成 PNG。**
- **这里是旧界面，只修错误。** 新界面用 Vue 另写，只出静态页面，见 [ui.md](../docs/rules/ui.md#技术)。不加新功能，不新加 Next 的服务器端功能。除了下一条，不为整理而改。
- **和后端通信、流式回答、公式处理抽成普通的 TypeScript，放进 `core/`，** 新界面还要用。里面不新写界面文字，只能引用自己、`contracts/` 和 `.dependency-cruiser.cjs` 里列出的包，`npm run architecture:check` 会检查。
- **旧位置只剩转到 `core/` 的一行：** `shared/{api,storage,auth}`、`features/chat/transport`、`features/chat/model/{protocol,attachments,answered-by,start-turn}.ts`、`features/chat/controllers/buildStartTurnInput.ts`、`features/chat/trace/{memory,answerer}.ts`、`features/chat/controllers/uploads.ts`，和 `lib/` 里的登录身份、公式、回答显示、书页编号、`code-languages.ts`、`random-uuid.ts`、`chat-idle-recovery.ts`、`attachment-limits.ts`、`photo-upload.ts`，以及和 `core/turn/`、`core/reading/` 同名的文件（`lib/reader/existing-api.ts` 现在叫 `core/reading/library-book.ts`）。只搬了一部分的，剩下的是页面或界面文字：`lib/` 里的 `workspace-scope.ts`、`learning-routes.ts`、`formula-copy.ts`、`ask-user-state.ts`、`mastery-question.ts`、`course-binding.ts`、`session-api.ts`、`doc-attachments.ts`，和 `features/chat/controllers/pending-attachments.ts`。改内容去 `core/`；测试要模拟，也写 `core/` 的路径，写旧路径挡不住核心层内部的调用。
- **`page-view/` 只画页面和报告学生做了什么。** 它不取接口、不认账号、不写界面文字，只能引用自己、`core/` 和 `pdfjs-dist`。旧阅读器自己管缩放和手势，因为书页图片和 PDF 共用一个缩放比例；滚轮和中键拖动的代码在 `page-view/gestures.ts`，只有一份。

交互上已经定下的几条：

- 固定选项里选一个，用下拉菜单；选了“自定义”才出现输入框。
- 不常改的默认项放二级菜单，例如联网搜索。聊天页不推荐开场问题。
- 课程草案卡只有一个“确认”按钮，“放弃规划”放在 ⋯ 菜单里。
- 管理页改了就是最终样子，不加草稿栏或“应用更改”栏。
- 新做的页面里，手机上表格改成两行一条的列表，不横向滚动；列表按拼音排序。

抄别人的组件时，按[来源和许可的写法](../AGENTS.md#来源和许可的写法)登记。

## 4. 验证

在 `web/` 下运行：

```bash
npm run check:fast   # 接口类型、依赖方向、类型、测试、lint、翻译、没人用的文件和依赖（knip）
npm run check        # 上面这些，再加构建和体积
```

- 用浏览器跑整套程序的测试，见[本机开发的测试表](../docs/development.md#测试)。
- 后端接口变了，先在仓库根目录运行 `python scripts/export_frontend_contracts.py`，再运行 `npm run contracts:generate`。
- 改了界面要真的打开页面，在 1400 和 390 两种宽度、浅色和深色下各走一遍。什么时候先出原型、怎么送审，见[设计规范的流程](../docs/design-guidelines.md#9-流程)。
