# api

后端的 HTTP 和 WebSocket 接口。

| 位置 | 内容 |
|---|---|
| `main.py` | 组装应用 |
| `run_server.py` | 开发时的启动命令 |
| `routers/` | 各组接口。改了要运行 `python scripts/build_router_index.py` |
| `stream_guard.py` | 登录失效后断开还开着的连接 |
| `static_pages.py` | 设了 `GRADUS_STATIC_DIR` 时提供静态界面，并在返回页面前检查登录 |
