# 冻结门禁：检索接口（后端一侧）

保护后端提供给讲解的两个检索接口：I2 查资料（`POST /internal/tm/retrieval/search`，`dt.retrieval_search.v5`），I3 取图（`POST /internal/tm/retrieval/figures`，`dt.retrieval_figures.v4`）。
使用接口的一侧在 [`tutor/gates/retrieval_contract_hygiene/`](../../../tutor/gates/retrieval_contract_hygiene/README.md)。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

## 保护什么

- **响应带版本**：两个接口都写 `schema_version`；I3 的字段正好是接口文件里那些，示例也符合。
- **请求的版本**：当前版本接受；别的字符串返回 `400 unsupported_schema_version`；不是字符串返回 `400 bad_request`。没写版本时，I2 返回 `bad_request`，I3 按当前版本处理。
- **I2 的 `intent`**：只有 `intent_id`、`intent_text`、`required_types` 三个字段进入检索；多出的字段忽略，不报错；缺字段、类型不对、值不合法返回 `bad_intent`。
- **I3 没有 `intent`**，带了就是 `bad_request`。
- 接口文件里 `intent` 是有名字的对象；检索内部的正则不写进接口文件。
- 错误的形状都是 `dt.error.v1`，版本不支持的错误有示例。

只从 HTTP 行为、接口文件和示例判断。固定的名字：`deeptutor/adapters/tm_service/intent_wire.py` 的 `RetrievalIntentWire.to_pipeline_mapping`，`contracts.py` 的 `SEARCH_SCHEMA_VERSION`、`FIGURES_SCHEMA_VERSION`。改名要连同这里一起改。

`conftest.py` 拦住外网，用两个桩代替检索，路由和签名是真的。

## 运行

在仓库根目录运行；默认的 `pytest tests` 也会跑到。只用合成的短文本，不调用模型。

```bash
python -m pytest -q -p no:cacheprovider tests/gates/retrieval_contract_hygiene
(cd tests/gates/retrieval_contract_hygiene && sha256sum -c FROZEN.sha256)
```
