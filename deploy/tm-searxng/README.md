# searxng 和 bridge

现在的后端用 Exa 和 Tavily 搜网页，不调用这两个容器。留着它们，是为了还能回退到用它们的 v0.2.2 镜像，那一版经 `DEEPTUTOR_TM_SEARXNG_URL` 找到 `bridge`。

不再需要回退时一起删掉：`deploy/prod/compose.yaml` 里的 `searxng`、`bridge`、`DEEPTUTOR_TM_SEARXNG_URL` 和 `app` 的 `depends_on.bridge`，`deploy/prod/.env.example` 里的 `SEARXNG_*` 和 `BRIDGE_*`，以及这个目录。

| 容器 | 地址，只在本机开放 | 做什么 |
|---|---|---|
| `searxng` | `http://127.0.0.1:8888/search` | 汇总各搜索引擎的结果，返回 JSON |
| `bridge` | `http://127.0.0.1:5000/search` | 给结果分类；`GET /health` 查看是否就绪 |

单独启动：

```bash
docker compose -f deploy/tm-searxng/compose.yml up --build -d
```

启动前在环境里设好 `SEARXNG_SECRET` 和 `BRIDGE_JEV_API_KEY`。`PIXABAY_API_KEY`、`SPRINGER_API_KEY`、`CORE_API_KEY` 可以不设，对应的引擎默认关闭。密钥不要写进 Compose、镜像或仓库。
