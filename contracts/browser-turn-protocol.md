# 网页和后端的一轮对话

网页通过 WebSocket 发起一轮对话、收事件，文件先用 HTTP 上传。这是后端和网页之间的协议，和后端交给讲解的 `tm.turn_request` 是两回事。

- 协议版本和最低网页版本都是 `9.0`，写在 `deeptutor/api/contracts/turn_protocol.py`，附件的模型在同目录的 `attachments.py`。OpenAPI 里的 `x-deeptutor-web-protocol-version` 也是它。
- 版本不同的网页，命令都会被拒绝（`unsupported_protocol_version`），并提示学生刷新。所以后端和网页要一起发布。
- 已删掉的 `mastery_answer`、`mastery_skip` 字段即使为 `null` 也拒绝，不提供兼容字段。以前保存的消息照样能读；旧作答只用于历史展示，不参与重试。

从旧网页升级的缓存处理及上线检查见[一次升级说明](../docs/browser-turn-v9-upgrade.md)。

## 编辑和重新生成

编辑时带上被改的消息 `edited_message_id`，和页面上最新的已保存消息 `newest_seen_message_id`。只有明确编辑或重新生成，才会去掉后面的对话；后面有页面还没见过的内容时，拒绝编辑。

编辑过的问题一旦保存，文件就归那条消息，哪怕这一轮后来失败。再发时用同一个 `client_submission_id`，或编辑那条消息。

### 不确定是否送达的重试

`POST /api/sessions/submission-retry` 使用独立路由，不回退到编辑接口。请求为：

```json
{"original_submission_id":"B","predecessor_submission_id":"A",
 "request":{"client_submission_id":"C","session_id":"s","content":"新的问法"}}
```

普通消息省略前序 `predecessor_submission_id`；它仅用于恢复原先 A→B 的编辑。

- 原提交、后继、前序、重试意图和请求摘要在 SQLite 事务里绑定；更换前序、内容或竞争同一个前序的另一条编辑链会被拒绝。
- B 已有真实用户行时返回 `status: "adopted"` 和 B 的编号及轮次；不取消轮次、不重复发起、不改历史。迁移后 C 已保存时也如此。
- 已受理但还没有用户行的活动轮次要求稍后重试。失败或取消且没有用户行时，返回 `status: "started"` 并用绑定的后继恢复。网页在看到真实用户行前保留后继副本。
- B 没有受理、A 已完成时，将 B 作为下一条消息追加，不覆盖 A 或后续内容；A 尚未结束时等待。A、B 都没受理时，原编号均设防重放标记。
- 恢复不是编辑或重新生成：服务端剥离 `edited_message_id`、`newest_seen_message_id`、`superseded_turn_id`、`regenerated_from_message_id`，不会因此作废历史学习记录。带编辑关联时也不沿用旧的 `parent_message_id`。
- 删除轮次与提交删除标记在同一个事务；旧库中已失去轮次引用、无法判明是否删除的记录拒绝自动重放。硬删除会话会清理恢复关联，只留无正文的必要编号标记。
- 原 A 已保存的上传，仅在同账号、同工作区、同会话且验证确属前序 A 时换为 `sent` 引用；不能借此复用其他消息的已用上传。
- `404`、`409`、`501` 或连接失败时保留缓存，不把重试改成普通发送或编辑。
- `409` 的 `detail.code` 为 `submission_recovery_pending` 时，提示稍后重试；为 `submission_recovery_review_required` 时，禁止自动重试，提示先复制保存、核对历史并请维护者确认。旧库 `unknown` 属于后一种，不会因等待转为可重放。
- 网页两个重试入口共用恢复路径；未结清的恢复后继不能直接改写。通过真实用户行对账后，按后继清理整条旧缓存链。认领刷新不改变当前会话或账号，只跟随实际活动轮，不订阅已完成轮。

## 消息里的附件

`StartTurnCommand.attachments[]` 只写文件的编号，不带内容：

| 一项 | 用途 |
|---|---|
| `{"type": "upload", "upload_id": "0123456789abcdef0123456789abcdef"}` | 为这条消息新上传的文件 |
| `{"type": "sent", "id": "a1b2c3d4e5f6"}` | 本对话已有的文件，编辑和重发时用 |
| `{"type": "quote", "text": "a selected passage"}` | 划选的文字，最多 12000 字符 |

- 是不是图片由后端按文件内容判断。名字和内容不符时，后端会改后缀，页面要显示返回的 `filename`。
- 新文件的 `upload_id` 就是它在对话里的 `id`，用来对上识别进度的事件。
- `regenerate` 不写文件，后端从保存的消息里取。

文件用不了时，不开始这一轮，也不保存消息：

| `error_code` | 意思 | 页面怎么做 |
|---|---|---|
| `attachment_unavailable` | 过期、已删除、已用在别的消息里、不是本人的，或不在本对话里，不区分是哪种 | 留住文字，请学生重新添加；`metadata.attachments` 列出是哪几个 |
| `attachment_size_exceeded` | 一条消息里新添加的文件合计超过 200 MB | 留住文字和文件 |

- 因为别的原因没发成，例如对话正忙，已上传的文件还能用。
- 断线后用同一个 `client_submission_id` 再发，得到的是已有的那一轮，哪怕文件已经用掉。
- 编辑时可以写已经在原消息里的上传，因为页面可能不知道它已经保存。
- 用 HTTP 改一条还没确认收到的消息（`POST …/submission-replacement`）时，同样的原因返回 `409` 和 `{"detail": {"code": "...", "message": "...", "attachments": [...]}}`。

## 上传文件

都要登录，只能看到自己的文件。

| 请求 | 回答 |
|---|---|
| `POST /files/uploads?filename=<name>`，请求体就是文件本身，不是 multipart；`Content-Type` 写文件类型 | `201` 和 `UploadedFile` |
| `GET /files/uploads/{upload_id}` | `200` 和 `UploadedFile`；没有了返回 `404` |
| `GET /files/uploads/{upload_id}/content` | 原文件，刷新页面后用来预览。图片、PDF 和纯文本在浏览器里打开，其他的下载 |
| `DELETE /files/uploads/{upload_id}` | `204`，已经没有了也是 |

```json
{"upload_id": "0123456789abcdef0123456789abcdef", "filename": "notes.pdf",
 "mime_type": "application/pdf", "size_bytes": 48213, "expires_at": 1798000000.0}
```

- 没发出去的文件保留 24 小时。不能续传，断了就从头来。
- PDF 和资料库能收的其他格式最大 200 MB，其余 80 MB。
- 每个账号没发出去的文件，合计最多 400 MB、200 个。
- 60 秒没有收到数据，或 10 分钟不到 1 MB，就当作断了。

拒绝时返回 `{"detail": {"error_code": "...", "message": "..."}}`，`message` 用学生的语言：

| 状态 | `error_code` |
|---|---|
| 400 | `upload_invalid`：没有能用的文件名、文件是空的、没收完，或连接断了、太慢；可以重新添加 |
| 413 | `upload_too_large`：超过这种格式的上限，`limit_bytes` 是上限 |
| 413 | `upload_quota_exceeded`：没发出去的太多，先发送或删除一些 |
| 507 | `upload_storage_full`：服务器空间不够 |
