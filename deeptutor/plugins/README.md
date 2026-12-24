# plugins

第三方插件：怎么声明、审批、安装和运行。官方功能包是另一回事，见 [modules](../modules/README.md)。可以运行的例子在 [`tests/fixtures/plugins/learning_echo/`](../../tests/fixtures/plugins/learning_echo/README.md)。

| 文件 | 内容 |
|---|---|
| `manifest.py` | 声明文件的格式，不认识的字段会被拒绝 |
| `registry.py` | 插件的状态：待审批、已启用、停用、不兼容、损坏等 |
| `lifecycle.py`、`transactions.py`、`distribution.py` | 安装、升级、回退 |
| `runtime.py` | 启动插件进程，传请求和事件 |
| `frontend.py` | 插件的静态页面 |
| `catalog.json`、`catalog.py` | 审核过的插件目录 |

## 声明

插件包里放 `deeptutor.plugin.json`（格式 `deeptutor.plugin/v1`），写明身份、版本、兼容范围、需要的权限、依赖和扩展。扩展的类型有 `tool`、`capability`、`loop_capability`、`visualizer`、`http_route`、`frontend_page`、`persistence_schema` 和 `app_connector`；最后两种只能声明，没有通用的执行接口。

发现插件时只读声明，不导入它的代码。名字和内置的相同时，用内置的。

## 安装和审批

- 只有管理员能装。来源是本地 wheel，或 `catalog.json` 里的条目：固定的 HTTPS 地址，核对大小和 SHA-256，不跟随跳转。不能填任意网址，也不会自动升级。
- 每个版本有自己的虚拟环境，不动后端的环境。
- 审批对应到具体的声明和安装包。重装、升级、回退都要重新审批；审批了也不会自动启用。
- 装失败时，原来能用的版本不受影响。状态在 `data/user/settings/plugins.json`。

## 运行

后端用插件环境里的 Python 启动它的进程，经标准输入输出传 JSON。

- 普通方式：一个请求，一个回答。
- 能力可以声明 `"transport": "ndjson-v1"`，逐行输出 `{"kind":"event","event":{...}}`，最后输出 `{"kind":"complete"}`。没有收到 `complete` 就断了，或某一行格式不对，这一轮算失败。
- 请求、输出、错误信息和时长都有上限。取消时停掉整个进程组。

## 接口和页面

- 接口在 `/api/plugins/<插件 ID><路径>`，不能顶替内置接口。即使声明为 `public`，也要先登录；声明为 `admin` 的还要是管理员。
- 插件收到方法、路径、查询参数和 JSON 正文，收不到 Cookie 和令牌。
- 页面在 `/api/plugins/<插件 ID>/pages/<扩展 ID>/`，末尾的斜杠不能省。只提供声明过的文件，在沙箱里运行，不能联网。

## 安全边界

**声明权限和审批都不是沙箱。** 插件进程只隔离了 Python 依赖，仍能访问服务器的文件和网络，装之前要审它的代码和依赖。
