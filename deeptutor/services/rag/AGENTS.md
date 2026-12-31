# 证据

证据管课本、学生的资料和题库。讲解或学务说要什么，它找出来，注明出处。

规则见 [evidence.md](../../../docs/rules/evidence.md)。代码分布见 [README.md](README.md)，一次查找怎么走、返回什么结论，见 [tm_service](../../adapters/tm_service/README.md)，服务实现和设置见[资料库检索服务](../../../library_search_service/README.md)，后端检索计划见[编排说明](../../../library_search_service/integration.md)。

## 1. 管什么，不管什么

- 只交回材料、出处和匹配程度，不说够不够用、可不可信，那由讲解判断。
- 不读学生的学习情况。学生的身份只用来核对权限、找出他自己的资料。
- 选题和判分归学务，讲法和要不要配图归讲解。

## 2. 哪些文件

以根目录的 [contexts.yml](../../../contexts.yml) 为准。容易弄错的几处：

- 归证据，但不在本目录：`deeptutor/learning/` 里的 `qbank/`、`exercise_index.py`、`lesson_evidence.py`；`deeptutor/adapters/tm_service/` 里的 `retrieval_*.py` 和 `citation_sources.py`；资料库、书目、文档解析和 `ocr_incremental/`。
- 不归证据：`deeptutor/learning/` 里的判分代码归学务。
- 文字识别本身是单独的服务，这里只管什么时候识别、结果怎么入库。
- `library_search_service/` 是证据里单独运行的资料库检索服务（Python 3.14），后端只经 `lib.*` 接口调用它，不导入它的代码。它不管账号授权、文件路径和后端业务流程。目录和命令见它的 [README](../../../library_search_service/README.md)，要做的事见[任务单](../../../docs/tasks/library-search-service.md)。
- 后端检索编排在 `pipelines/library_search/`：`search.py` 组织课本检索，`own_libraries.py` 组织学生资料检索，`recall.py` 组织召回计划与定位读取，`other_language.py` 处理异语言候选，`web_fallback_config.py` 保存网页补搜门槛。
- 解析和切段在 `pipelines/library_search/document_parsing.py`（`LibraryDocumentParser`），切段参数在 `chunking.py`，解析签名在 `parse_signatures.py`，分词在 `tokenizer.py`，幻灯片后缀在 `slides.py`，章节标题在 `section_view.py`，需要重建的异常在 `errors.py`。全文索引只由资料库检索服务读写；后端读取文档清单、段落和图走 `library_search_readers.py` 或客户端，不直接打开全文索引 SQLite 文件。

## 3. 公开接口

别的块只用这些入口，没有合适的就停下来报告，不直接打开题库、资料库设置或识别缓存。

| 入口 | 用途 |
|---|---|
| `/internal/tm/retrieval/search`、`/internal/tm/retrieval/figures`、`/internal/tm/source/text` | 讲解找材料、取图、取原文 |
| `deeptutor/adapters/tm_service/retrieval_endpoint.py` 的 `search_in_process` | 给学务用，参数是完整的 `dt.retrieval_search.v6` 请求（含 grant），和 HTTP 路由走同一个 `handle`，包括验 grant 和授权；错误抛 `RetrievalSearchError`，带相同的 `status`、`code`、`message`，未配置时为 `404 retrieval_not_configured` |
 | `UnsentUploads`、`claim_uploads`、`return_uploads` | 后端上传暂存、发送认领和拒绝后的归还，不调用检索服务 |
 | `resolve_attachment_original(session_id, attachment_id, filename)`、`owned_document(session_id, attachment_id)` | 按证据登记核对当前账号与工作区，读取同编号原文件或归属；不存在与无权都返回 `None` |
 | `install_attachment_activity_lookup(lookup)` | 程序组装时传入对话的活动查询；证据不导入会话代码 |
| `deeptutor/services/rag/__init__.py` 导出的名字 | 后端其他代码。`read_source_text`、`source_text_image` 不查权限，调用方要先查 |
| `UnsentUploads`、`claim_uploads`、`return_uploads` | 后端上传暂存、发送认领和拒绝后的归还，不调用检索服务 |
| `resolve_attachment_original(session_id, attachment_id, filename)`、`owned_document(session_id, attachment_id)` | 按证据登记核对当前账号与工作区，读取同编号原文件或归属；不存在与无权都返回 `None` |
| `install_attachment_activity_lookup(lookup)` | 程序组装时传入对话的活动查询；证据不导入会话代码 |
| `deeptutor/evidence/catalog.py`、`deeptutor/services/kb_catalog/books.py` 的 `BookCatalog` | 书目 |
| `deeptutor/api/routers/` 的 `kb_catalog.py`、`knowledge.py` | 管理页面；`kb_catalog.py` 还有书架用的阅读位置和最近在读 |

接口文件是 [contracts/](../../../contracts/CONTRACTS.md) 里的 `dt.retrieval_search`、`dt.retrieval_figures`、`dt.source_text` 和 `dt.error`。`contracts/vendor/gradus-ocr/` 由识别服务提供，只同步，不手改。

## 4. 容易踩的坑

- **“没查成”和“没有好材料”是两种结论。** 查询出错时不联网，也不能说成没有材料。
- **段落的编号不能变。** 引用和学习记录都靠它找回原文，所以重新解析和重建索引只能由人明确触发，部署时不做。
- **页码有两种。** `page_index` 从 0 数物理页，用来定位；`page` 是给人看的。不要按名字换算。
- **匹配分是精排给的 0–1 分。** 没有分数时如实留空，不拿关键词的分数顶替。
- **自己的资料每次都现查归属。** 查不清是谁的就不用，并写明原因。
- **没读出来的页写明没读到，** 不当成空白页。原文件只随对话或资料删除；解析失败、超时只清这次的结果。
- **选图时，图和问题不对口就不给。** 选图失败，只留正文里明确提到的图。门槛在 `deeptutor/services/jev_thresholds.py`，不为了让测试通过去放宽。
- **判断模型连续出错会暂停一分钟，** 见 `deeptutor/services/jev/cooldown.py`。这期间按它不可用处理，不要另加重试。给它看图要带请求头 `TypeSafe-Danger-Zone-Images`。
- **换判断模型或改写检索词的模型，** 要先重新核对门槛和查找效果。

- **服务的契约模型不导入 FAISS。** 后端会在另一个 Python 版本里导入这些模型。SQLite 和 FAISS 文件只在服务的 `storage/` 里读写；HTTP、检索和写入流程只调用 `storage/` 公开的函数，不直接导入 `sqlite3`。阻塞的计算和存储调用经 `runner.py` 交给有界线程池。

还没清理的，不要照着写，也不要在上面加东西：

- 图的接口还返回 `viz_suggested`（建议另外画图）。
- 请求里还能带 `learned_disciplines`（学过哪些学科），没人填。
- 题库有两处代码在写：`QuestionBankStore` 和习题索引。
- 证据和学务还互相直接引用代码，列在 `pyproject.toml` 的 `ignore_imports` 里。

## 5. 词表

只收说明问题要用的词，不收代码里的名字。

**检索与材料**

| 词 | 定义 | 归属 |
|---|---|---|
| 检索请求 | 讲解提出的找材料请求：要讲清的内容（结合前文说完整，不写关键词）加请求标准 | 讲解的词（见 `tutor/docs/domain/glossary.yml`），证据按它工作 |
| 请求标准 | 材料要符合的条件：要学生发来的内容还是参考材料、内容类型（定义、定理、例题、习题、图、表等）、学科、优先的课本（只加权不限制）、限定的课本（默认不限定） | 讲解定，证据照办 |
| 材料 | 证据交回的一段内容，符合请求标准；分文字材料与图表材料两种 | 证据 |
| 图表材料 | 原书的一幅图或一张表，按图片交回，附图题、图注（表注）与出处 | 证据 |
| 图题 | 图表的编号与标题，如“图 3-2 DNA 复制叉” | 证据 |
| 图注 | 图表下方的说明文字；表格的叫表注 | 证据 |
| 出处 | 材料来自哪本课本哪一页，或哪个网页；页码由程序确定，学生能跳回原文 | 证据 |
| 来源类型 | 材料从哪里来：课本、网页、学生提供；学生提供分我的资料与附件两种 | 证据 |
| 学生提供的材料 | 学生给的链接或文件，经证据抓取或解析后作为材料交回，注明来源类型 | 证据 |
| 来源特征 | 网页材料的事实信息：站点类型（官方、学术、百科、论坛、个人博客）、发布方、发布日期；不给可信度分数 | 证据 |
| 匹配程度 | 材料与请求对得上的程度，如实标注；不下“够不够用”的结论 | 证据 |
| 未覆盖的内容 | 检索请求里要讲清、但没有找到对应材料的部分，如实交回 | 证据 |

**资料**

| 词 | 定义 | 归属 |
|---|---|---|
| 资料 | 学生或管理员放进来的一份文件（PDF、图片、文档），是总称。每份资料都在一个资料库里，有自己的资料编号，引用和取原文都按资料编号，不按库。按它在哪种库里分成附件和书，不看它从哪里来 | 证据 |
| 资料编号 | 一份资料的编号，不论它在哪个库里都不变；引用、取原文都用它。资料在库和库之间移动，编号和引用不变 | 证据 |
| 资料库 | 一组资料，有一个所有者和一份访问名单（谁能读、谁能写）；名单本身是授权，归账号与授权。分我的资料、共享库、对话附件库三种，种类决定库什么时候删、找材料时排在哪一档 | 证据 |
| 我的资料 | 所有者是学生本人的资料库 | 证据 |
| 共享库 | 名单里给了其他人读权限的资料库，所有者是管理员或某位同学。课本放在一个共享库里，按学科标签分类，不按学科拆库 | 证据 |
| 对话附件库 | 一个对话的附件组成的资料库。所有者是学生本人，名单里只有本人。生命周期挂在对话上：对话记录发出“对话删了”的通知，证据删掉这个库。对话 30 天没动时清掉读出的文字和索引，再用时重新读。只用关键词召回再精排，不算向量 | 证据 |
| 未发送 | 证据在后端按账号管理的上传暂存状态。只有上传登记、原文件、账号配额和 24 小时清理，不是资料库，不在服务里建库。发送时一次加锁登记归入对话附件库，不调服务；服务里还没有它的段落。不参与找材料，讲解也读不到 | 证据 |
| 添加者 | 把某份资料放进库的人；只有添加者本人或管理员能删改这份资料 | 证据 |
| 附件 | 对话附件库里的资料：随一句话发出的文件，或工作区里这一轮生成、交给学生的文件。只在这个对话里用，消息里只存它的引用 | 证据 |
| 书 | 存进书架的资料，在我的资料或共享库里。超过 150 页的 PDF 或超过 80 MB 的文件，发出时自动存进“我的资料”，所以算书 | 证据 |
| 保存到我的资料 | 把一个附件从对话附件库移进“我的资料”，成为一本书。文件不复制，消息里的引用照样能打开，删对话时它不跟着删。太大的文件自动这样做；不论自动还是学生手动，移走后仍算这个对话的文件，找学生发来的内容时照样先查到；书库里已有同一份就不另存。学生从“我的资料”删掉后，对话里也不再提供 | 证据 |
| 解析 | 把资料转成可用的文字与页面；附件与入库的书各走自己的流程 | 证据 |
| 解析状态 | 待解析、解析中、已解析、解析失败；失败可重试 | 证据 |
| 原文件、解析产物 | 原文件一直保留；解析产物可以清理，需要时重新生成 | 证据 |
| 短资料、长资料 | 按页数分，20 页为界。短资料不切段，按需整份或部分交回；长资料切段检索，取原文时只给几页或一节 | 证据 |
| 取原文 | 讲解按资料编号提出的请求：要全文、几页或某一章节，可附页面图片。长资料只给几页或一节，不给全文；未发送的文件读不到。文件里的公式以识别出的文字为准；学生发的照片直接看原图 | 讲解提出，证据照办 |
| 资料库检索服务 | 证据里的一个独立服务，单独一个容器：全文检索、向量检索、精排、算向量、写索引、重建和状态。只认资料库的标识，不认账号和对话 | 证据 |
| 课程资料 | 学生挂到自己课程上的资料；检索时只加权不限制 | 学务挂，证据加权 |

**课本**

| 词 | 定义 | 归属 |
|---|---|---|
| 课本 | 用途为教材、手册等的书，由“哪个资料库、库里哪份文件”确定是哪一本。权限按资料库管理，不逐本给 | 证据 |
| 著录信息 | 课本的作者、出版社、年份、版次、ISBN 等著录项 | 证据 |
| 用途 | 课本的属性：教材、手册、考研辅导等；检索按用途分开 | 证据 |
| 学科 | 课本的属性，一本课本可属一个或多个学科；本轮按哪个学科检索由讲解在请求标准里给出 | 证据 |
| 阅读位置 | 一个账号在一本课本或资料里最后翻到的页，和翻到那页的时间。只用来回到那一页，不表示学过 | 证据 |
| 最近在读 | 一个账号有阅读位置、现在还能打开的课本和资料，按时间从新到旧 | 证据 |

**题库**

| 词 | 定义 | 归属 |
|---|---|---|
| 题库 | 课本附带或单独导入的习题集合；只有证据写入 | 证据 |
| 习题 | 题库中的一道题，作为材料的一种内容类型交回：题干、所在课本与章节、原书标记（如星号、“基础/提高”，有则照录） | 证据 |
| 参考解答 | 习题的解答。判分用的，经只对学务开放的入口给出；讲解查材料时，答案照常返回，并标明这是答案 | 证据 |

练习近期不做。讲解要讲书上某道题，直接向证据查。

## 6. 验证

在仓库根目录运行：

```bash
ruff check deeptutor/ && lint-imports && python scripts/check_architecture.py
python -m pytest -q tests/services/rag tests/services/kb_catalog tests/acceptance/question_bank tests/acceptance/question_sources tests/adapters
python -m pytest -q tests/contracts tests/acceptance/ocr_vendor_schema tests/acceptance/ocr_boundary   # 改了接口或识别
# 改了资料库检索服务，用 Python 3.14 运行：
python -m pytest -q --confcutdir=tests/library_search_service tests/library_search_service
python -m pytest -q --noconftest tests/checks/test_library_service_boundaries.py
```

用编的资料测试，不读真实课本和学生文件。
