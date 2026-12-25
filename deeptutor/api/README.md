# api

后端的 HTTP 和 WebSocket 接口。

| 位置 | 内容 |
|---|---|
| `main.py` | 组装应用 |
| `run_server.py` | 开发时的启动命令 |
| `routers/` | 各组接口。改了要运行 `python scripts/build_router_index.py` |
| `stream_guard.py` | 登录失效后断开还开着的连接 |
| `static_pages.py` | 设了 `GRADUS_STATIC_DIR` 时提供静态界面，并在返回页面前检查登录 |
| `security_guard.py` | 可选的请求过滤，见下 |

## 请求过滤

用 [fastapi-guard](https://github.com/Guard-Core/fastapi-guard) 挡掉可疑请求，默认关闭，关闭时不导入这个包。它在应用里过滤，不经反向代理直接访问后端端口时也有效。

| 检查 | 不通过时返回 |
|---|---|
| 允许和拒绝的 IP 名单 | 403 |
| 每个地址的请求数，默认 60 秒 300 次 | 429 |
| 网址、查询参数和请求头里的攻击特征 | 400，多次命中会暂时封禁 |

不检查请求正文，因为问题和文档是自由文字；不检查 WebSocket。计数存在各个进程里，开多个后端进程时，实际上限按进程数成倍增加。

启用：

1. 装依赖：`python scripts/install_extras.py guard`，容器里设 `DEEPTUTOR_EXTRAS=guard`。
2. 在 `data/user/settings/system.json` 里写 `"security_guard": {"enabled": true}`，其他键不写就用默认值。不在容器里时，也可以用 `DEEPTUTOR_GUARD_*` 环境变量。
3. 重启后端。没装依赖或 IP 写错，会拒绝启动。

| 键 | 默认 | 说明 |
|---|---|---|
| `rate_limit`、`rate_limit_window` | 300、60 | 后台轮询也算在内，设小了会误伤正常使用 |
| `trusted_proxies` | 本机 | 只相信这些地址送来的 `X-Forwarded-For`。前面有反向代理时要把它加进来，否则所有人都算成代理那一个地址 |
| `exempt_ips` | 本机 | 只免除请求数限制 |
| `whitelist`、`blacklist` | 空 | IP 或 CIDR |

- 自带的界面转发请求时去掉了浏览器的地址，后端看到的都是本机。所以经界面来的请求不限次数；设了 `whitelist` 就必须加上 `127.0.0.1` 和 `::1`，否则界面用不了。
- 自己启动 uvicorn 时要带 `--no-proxy-headers`，否则客户端能伪造地址。
- 监听 `::` 时，代理的地址要另写一份 IPv4 映射形式，如 `::ffff:10.0.0.0/104`。
- 没开 SSRF 特征检查，因为它会把浏览器正常带上的局域网 `Referer` 当成攻击。
