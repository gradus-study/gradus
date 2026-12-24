# subagent

让对话把任务交给外部的 agent 程序，如 Claude Code、Codex 或 Hermes。新增一种要写一个后端类，登记到 `registry.py`，可选的模型写进 `models.py`。设置在 `subagent.json`。

## 同步 Claude Code 的模型列表

- 优先用官方的 Agent SDK 读取，要先运行 `python scripts/install_extras.py claude-code`。不发推理请求，也不保存账号信息。
- 没有 SDK 或读取失败时，改从命令行界面里读。都失败就保留上次的 `claude_models_cache.json`。
- 列出来不代表这个账号有权用，也不代表还有额度。

## 远程的 Hermes

`hermes_remote` 经 HTTP 调用另一台机器上的 Hermes 网关，工具在那边运行。接口见 [Hermes 的说明](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server/)。

| 设置（`backends.hermes_remote`） | 说明 |
|---|---|
| `enabled` | 是否允许对话使用 |
| `base_url` | 网关地址，不能带账号、查询参数或片段；可以带 `/p/<profile>` |
| `api_key_env` | 存放密钥的环境变量名，默认 `DEEPTUTOR_HERMES_REMOTE_API_KEY` |
| `idle_timeout_seconds` | 多久没有新事件就停，默认 600 |
| `model`、`effort`、`system_prompt`、`auto_approve` | 和本地后端相同 |

- 密钥只从环境变量读，不存进设置，接口也不返回。
- 每个对话用自己的会话 ID，不能共用。对方说会话不存在时，重新开始，不带旧历史。
- 接着旧会话时，只带最近 40 条用户和助手的消息。
- 取消或长时间没有事件时，会请网关停掉任务。启动请求不自动重试，免得跑两次。
- 不跟随跳转，也不发送附件，因为它的接口不收文件。
- 每次请求都写明是 DeepTutor 发来的，要求直接回答，防止两边互相转交。
