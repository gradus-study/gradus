# search

网页服务：搜网页、读网页、找论文、读 GitHub 仓库。别的块只用 `web_service_impl.py` 的 `WebServiceFacade`，类型在 `web_service.py`。工具不能直接导入搜索提供方，由 `pyproject.toml` 的 `tools-to-web-service` 检查。

| 操作 | 输入和输出 |
|---|---|
| `search(SearchQuery)` | 查询词和来源；返回命中列表，以及每个来源各自的状态 |
| `fetch(FetchQuery)` | 网址，或来源内的标识 `ref`，二选一；返回正文 `Page`，失败抛 `WebServiceError` |
| `list_sources()` | 有哪些来源、配置好没有、有什么限制 |

操作只读，没有事件。输入里没有凭据、账号和任意透传的选项，凭据由 `CredentialResolver` 在内部注入，所以模型换不了账号。

## 来源

每个来源一个文件，在 `sources/`。

| 来源 | 搜索 | 读取 | 凭据和限制 |
|---|---|---|---|
| `web` | 默认先 Exa 后 Tavily，管理员可以另选 | Jina Reader | `EXA_API_KEY`、`TAVILY_API_KEY`；读网页不需要密钥 |
| `arxiv` | 有 | 书目、PDF 正文和页面图 | 全进程共用 3 秒间隔，要排很久就立即报 `rate_limited`；超过 500 页不读 |
| `zotero` | 有 | 无 | 用户自己的 `user_id` 和密钥，只能搜自己的文献库 |
| `github` | 无 | 仓库文件 | `GITHUB_TOKEN` 只给管理员本人的请求用 |

读取按网址选来源：arXiv 论文读 PDF，GitHub 只有仓库首页走 `github`，其余走 `web`。只给了网址、专用来源又没读到主要内容时，改读网页；用 `ref` 或指定了文件、页码的不改。一次读取合计不超过 45 秒。

## 默认搜索链

实现在 `providers/auto.py`，用量在 `quota.py`。

- 没配密钥的跳过；出错、超时或额度用完才换下一家。一家正常回答但没有命中，就是没有结果，不再问下一家。
- **两家都没回答是失败，不能当成“没有结果”。**
- 讲解找材料时补搜网页，总是用这条链。管理员把搜索设成 `none`，只关掉对话里的网页搜索。
- 额度用完停 6 小时，密钥被拒停 10 分钟，限流或连续两次故障停 60 秒。
- 本月用量记在 `data/system/search_usage.json`，到 `GRADUS_EXA_MONTHLY_USD`（默认 9.5）或 `GRADUS_TAVILY_MONTHLY_CREDITS`（默认 990）就停到下月。请求发出后没有回报用量的，按一次的标价算。两个部署共用密钥时各记各的，要分别设低上限。
- 只发送检索词和条数，不发送账号和对话标识。

## 错误和不确定的结果

错误码是固定的一组，见 `web_service.py` 的 `ErrorCode`，按状态码和异常类型判断，不把提供方的原文当错误码。一个来源失败，不影响其他来源的结果。

- 没读到不等于不存在：GitHub 目录被截断时，没列出的文件记为 `unverified`，不说成 `not_found`。
- 论文工具要分清“检索失败”和“没有找到”。
- 只读到摘要时要注明。

`deeptutor/services/research/` 只解析标识、选文件和读 PDF，不联网。
