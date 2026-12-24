# 网页和后端的一轮对话

网页通过 WebSocket 发起一轮对话、收事件，文件先用 HTTP 上传。这是后端和网页之间的协议，和后端交给讲解的 `tm.turn_request` 是两回事。

- 协议版本和最低网页版本都是 `8.0`，写在 `deeptutor/api/contracts/turn_protocol.py`，附件的模型在同目录的 `attachments.py`。OpenAPI 里的 `x-deeptutor-web-protocol-version` 也是它。
- 版本不同的网页，命令都会被拒绝（`unsupported_protocol_version`），并提示学生刷新。所以后端和网页要一起发布。
- 已删掉的字段不再接受。以前保存的消息照样能读；重新生成或重发时，先去掉保存下来的旧字段。

## 编辑和重新生成

编辑时带上被改的消息 `edited_message_id`，和页面上最新的已保存消息 `newest_seen_message_id`。只有明确编辑或重新生成，才会去掉后面的对话；后面有页面还没见过的内容时，拒绝编辑。

编辑过的问题一旦保存，文件就归那条消息，哪怕这一轮后来失败。再发时用同一个 `client_submission_id`，或编辑那条消息。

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
