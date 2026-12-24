# 冻结门禁：检索接口（讲解一侧）

保护讲解怎样用两个检索接口：I2 查资料（`dt.retrieval_search.v5`），I3 取图（`dt.retrieval_figures.v4`）。
提供接口的一侧在 [`tests/gates/retrieval_contract_hygiene/`](../../../tests/gates/retrieval_contract_hygiene/README.md)。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

## 保护什么

- 接口文件写明版本号：I3 的响应必须带 `schema_version`，示例里的版本和客户端的常量一致。
- I2 的 `intent` 是有名字的对象，只有三个字段；讲解真实发出的请求符合接口文件。
- **版本对不上不能当成没查到**。响应的版本不对，或者对方返回 `400 unsupported_schema_version`，客户端都抛 `BridgeFatalError`，中间各层不吞掉它；这一轮以 `error`、`done` 两个事件结束，不发学习事件。
- 普通的检索错误（例如没有知识库）仍然降级：这一轮照常回答，并带上检索状态。

用例名里的 `vendored` 指仓库根目录 `contracts/` 里的接口文件。

| 文件 | 内容 |
|---|---|
| `test_consumer_contract_gate.py` | 用例 |
| `gate_support.py` | 路径、接口校验、照脚本回答的假端点 |
| `conftest.py` | 拦住外网、真实的 `Pipe`；桩模型和检索服务来自 `tests/integration/test_tm_bridge.py` |

固定的名字：`tm.host.ports.BridgeFatalError`、`service.tm_service.bridge.DeepTutorBridgeClient` 和 `FIGURES_SCHEMA_VERSION`、`tm.services.bridge.BridgeRetrievalFlow.retrieve_requests`、`service.tm_service.app.create_app`。改名要连同这里一起改。

## 运行

在 `tutor/` 里运行。CI 也这样跑每个门禁。只用合成的短文本，只连本机的桩服务，不调用模型。

```bash
python -m pytest -q -p no:cacheprovider gates/retrieval_contract_hygiene
(cd gates/retrieval_contract_hygiene && sha256sum -c FROZEN.sha256)
```
