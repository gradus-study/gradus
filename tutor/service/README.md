# tm-service

讲解的 HTTP 入口。在 `tutor/` 目录下启动：

```bash
sh service/start.sh
```

本机要填哪些值，见 [本机开发](../../docs/development.md#本机跑讲解要填哪些模型配置)；容器里的在 `deploy/prod/compose.yaml` 的 `tm-service`。

## 环境变量

| 变量 | 必填 | 说明 |
|---|---|---|
| `TM_SERVICE_TOKEN` | 是 | 后端调用时带的凭据，没有就不启动 |
| `TM_RETRIEVAL_URL`、`TM_RETRIEVAL_TOKEN` | 是 | 后端的地址，和调用它的凭据。凭据至少 16 个字符，不能和 `TM_SERVICE_TOKEN` 相同 |
| `TM_ALLOW_NULL_RETRIEVAL` | 否 | 设成 `1`，上面两个都没填时也能启动，只供开发；只填一个仍不行 |
| `TM_RETRIEVAL_TIMEOUT_SECONDS` | 否 | 检索的等待上限，默认 150 |
| `TM_MODEL_BASE_URL` | 否 | 兼容 OpenAI 的模型端点 |
| `TM_MODEL_API_KEY_ENV` | 否 | 存放模型密钥的变量名，默认 `GOMODEL_API_KEY` |
| `TM_MODEL_REGISTRY_PATH` | 否 | 模型注册表，默认 `$TM_RUNTIME_DIR/model_registry.json` |
| `TM_MODEL_CAPABILITIES_PATH` | 否 | 哪些模型能看图，默认 `$TM_RUNTIME_DIR/model_capabilities.json`。键是注册表里的 `model`，没列出的按不能处理 |
| `TM_VALVES_PATH` | 否 | 设置项，默认 `service/tm_service/valves.json` |
| `TM_JEV_URL`、`TM_JEV_API_KEY_ENV`、`TM_JEV_MODEL` | 否 | 判断学科的模型：端点；存放密钥的变量名，默认 `OPENROUTER_API_KEY`；模型名，空着用注册表里的 |
| `TM_RUNTIME_DIR` | 否 | 提示词等文件的目录，默认 `plugin/runtime` |
| `TM_HOST`、`TM_PORT` | 否 | 监听的地址和端口。`start.sh` 默认 `0.0.0.0:8000` |

签发授权的 `TM_RETRIEVAL_SECRET` 只属于后端，这里不需要。

## 接口

`POST /v1/turns` 收 `tm.turn_request.v10`，返回 NDJSON，每行一个 `tm.stream_event.v10` 事件。格式见 [`contracts/`](../../contracts/CONTRACTS.md)，请求的样例在 `contracts/examples/tm.turn_request.v10/`。`GET /healthz` 查看是否在运行。

```bash
curl -N -H "Authorization: Bearer $TM_SERVICE_TOKEN" -H 'Content-Type: application/json' \
  -d @../contracts/examples/tm.turn_request.v10/request.minimal.json http://127.0.0.1:8000/v1/turns
```

- 正常结束只有一个 `done`，在最后一行。失败时，`error` 紧接在 `done` 之前。
- 对方断开连接，这一轮就取消，不再调用模型。
- 接收边界只丢弃校验失败的 `metadata.deeptutor.learner_record`，不记录其内容，
  这一轮照常讲；契约模型仍严格校验。其他请求错误仍拒收，
  损坏的 `mastery_snapshot` 仍中止这一轮，即使摘要也同时损坏。
- 学生记录摘要和详情只进规划器。`read_learner_record` 按本轮已发的 `m`、`t`、`c`
  编号读取，grant 绑定学生和轮次；`s` 自述全文在摘要中，没有单独详情。
  每轮最多三次，独立于历史读取，失败、重复、翻页和参数错误都计数。
  读取纳入全局工具时间预算；普通失败不阻断讲解，`BridgeFatalError` 仍中止整轮。
  JSON 无工具模式只见摘要，不能打开详情。日志不记录摘要、编号、详情或供应方错误正文。

## 换模型

在 `valves.json` 里写 `planner_model` 和 `writer_model`，值是注册表里的 `id`，不是供应商的模型名；空着用注册表的默认值。

规划器的一次调用发出 8 秒还没有输出，就再发一份相同的请求，先有输出的那份算数，另一份停掉。`planner_second_model` 可以让第二份走另一家供应商；空着就用规划器自己的模型。日志里的 `second_requests` 记着哪份先到；被停掉的那份用了多少，供应商不返回，写作 `unknown`。

- 注册表里没有的 `id`，服务拒绝启动，报错里写明是哪一项。
- 两个文件每轮都重新读。运行中写错，这一轮在规划前失败，日志 `turn_outcome` 里有 `reason=model_not_registered`。
- 不认识的设置项或无效的 `dialogue_experiment` 会使服务拒绝启动，错误指出字段名。

凭据不写日志：上游的错误文字、每个事件和日志都会先去掉它们。
