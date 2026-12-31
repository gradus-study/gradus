# 自己部署 Gradus

写给要在一台服务器上部署的人。配置都在 [`deploy/prod/`](../deploy/prod/compose.yaml)，在自己电脑上开发见 [development.md](development.md)。

## 需要什么

- 一台 Linux 服务器，装有 Docker 和 Docker Compose。各容器的内存上限合计约 6.75 GB，`compose.yaml` 按 4 核 8 GB 以上的机器设定。
- 两个域名，一个给 Gradus，一个给登录服务 Casdoor；再加一个终止 HTTPS 的反向代理。[Caddyfile.snippet](../deploy/prod/Caddyfile.snippet) 是 Caddy 的写法。
- 模型供应商的密钥。讲解的模型调用默认经过网关 GoModel。

| 容器 | 做什么 |
|---|---|
| `app` | 界面和后端，只在 `GRADUS_WEB_PORT` 上开端口 |
| `tm-service` | 讲解 |
| `library-search` | 资料库检索服务（独立镜像、只在内部网络，不开端口） |
| `gomodel` | 模型网关 |
| `casdoor` | 账号和权限，不开端口，经反向代理访问 |
| `searxng`、`bridge` | 旧版本的网页搜索，现在的 `app` 不用；`app` 的 `depends_on` 仍等 `bridge` 健康，所以要一起启动 |

## 镜像

`app` 和 `tm-service` 用同一个镜像，由根目录的 [Dockerfile](../Dockerfile) 构建，所以两边的接口版本总是一致。

`library-search` 使用单独的镜像，由 [`library_search_service/Dockerfile`](../library_search_service/Dockerfile) 构建（基于 Python 3.14 和 FAISS），生命周期与 `app`、`tm-service` 独立。后端启动时会核对 `library-search` 返回的接口版本，对不上就报错。

- 自己构建：在根目录运行 `docker build --target production -t gradus:local .`，把 `GRADUS_APP_IMAGE` 设成 `gradus:local`；资料库检索服务运行 `docker build -f library_search_service/Dockerfile -t gradus-library-search:local .`，把 `LIBRARY_SEARCH_IMAGE` 设成 `gradus-library-search:local`。
- 用 GitHub 构建：推送 `gradus-v<版本>` 标签，`Release app image` 就会同时构建并发布 `gradus` 和 `gradus-library-search` 两个镜像。标签只有组织 Owner 能建。版本号要和 `deeptutor/gradus_version.py` 的 `PRODUCT_VERSION` 一致。镜像推到仓库所有者的 GHCR，运行结果的摘要里各有带 digest 的完整引用；`GRADUS_APP_IMAGE` 和 `LIBRARY_SEARCH_IMAGE` 分别填它们，内容就不会变。

## 环境变量

服务器上放整个 `deploy/` 目录，`bridge` 的镜像在启动时从里面构建。

`cd deploy/prod && cp .env.example .env && chmod 600 .env`，再填值。全部名字见 [.env.example](../deploy/prod/.env.example)，不要提交 `.env`。

| 变量 | 用途 |
|---|---|
| `GRADUS_APP_IMAGE`、`LIBRARY_SEARCH_IMAGE` | 上面的两个镜像 |
| `GRADUS_DATA_DIR`、`LIBRARY_SEARCH_DATA_DIR`、`TM_CONFIG_DIR`、`GOMODEL_DATA_DIR`、`GOMODEL_CONFIG_DIR`、`CASDOOR_DATA_DIR`、`CASDOOR_CONFIG_DIR` | 服务器上的目录，写绝对路径 |
| `GRADUS_WEB_BIND`、`GRADUS_WEB_PORT` | 界面监听的地址和端口，默认只监听本机 |
| `TM_SERVICE_TOKEN`、`TM_RETRIEVAL_SECRET`、`TM_RETRIEVAL_TOKEN` | 后端和讲解之间的凭据，各自随机生成，互不相同，至少 16 个字符 |
| `LIBRARY_SEARCH_TOKEN`、`LIBRARY_SEARCH_EMBED_URL`、`LIBRARY_SEARCH_RERANK_URL`、`LIBRARY_SEARCH_EMBED_MODEL`、`LIBRARY_SEARCH_RERANK_MODEL`、`LIBRARY_SEARCH_API_KEY_ENV`、`LIBRARY_SEARCH_API_KEY`、`LIBRARY_SEARCH_WORKER_THREADS`、`LIBRARY_SEARCH_OMP_THREADS` | 后端和资料库检索服务之间的令牌，以及只交给 `library-search` 的向量/重排地址、模型和线程数 |
| `GRADUS_SESSION_SIGNING_KEY` | 给登录凭证签名，至少 32 个随机字节；换掉后所有人要重新登录 |
| `GRADUS_BROWSER_ORIGINS` | 用户访问的网址，如 `https://gradus.example.com`；别的来源会被拒绝 |
| `GRADUS_OIDC_REDIRECT_URI`、`GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI`、`GRADUS_OIDC_STATE_KEY` | 登录和退出后回到的地址，以及登录过程的加密密钥 |
| `CASDOOR_PUBLIC_URL`、`CASDOOR_APPLICATION`、`CASDOOR_CLIENT_ID`、`CASDOOR_CLIENT_SECRET` | Casdoor 的网址，和 Gradus 登录用的应用 |
| `CASDOOR_PROVISION_APPLICATION`、`CASDOOR_PROVISION_CLIENT_ID`、`CASDOOR_PROVISION_CLIENT_SECRET` | 另一个 Casdoor 应用，只用来写入账号和权限 |
| `CASDOOR_READINESS_USER_ID` | 健康检查读取的普通账号的 ID |
| `CASDOOR_INIT_ADMIN_PASSWORD` | Casdoor 管理员的初始密码，只在第一次启动时用 |
| `GOMODEL_MASTER_KEY`、`GOMODEL_API_KEY` | 网关的管理密钥；讲解调用网关的密钥（只注入 `tm-service`，不注入 `app`；知识库检索使用 `LIBRARY_SEARCH_API_KEY`） |
| 供应商密钥 | 传给网关，名字见 `compose.yaml` 里 `gomodel` 的 `environment`，只填用到的 |
| `OPENROUTER_API_KEY` | 判断检索结果是否相关的模型 |
| `EXA_API_KEY`、`TAVILY_API_KEY` | 网页搜索，都不填就没有；每月上限用 `GRADUS_EXA_MONTHLY_USD`、`GRADUS_TAVILY_MONTHLY_CREDITS` 改 |
| `SEARXNG_SECRET`、`BRIDGE_JEV_API_KEY` | `searxng` 和 `bridge` 启动时必须有值 |

容器内的端口、跨域来源、`cookie_secure` 这类设置，以 `$GRADUS_DATA_DIR/user/settings/` 里的 JSON 为准，写成环境变量不起作用。

## 第一次启动

下面的 `compose` 指 `docker compose --env-file .env -f compose.yaml`，在 `deploy/prod` 里运行。第 1、4 步的命令要用到 `.env` 里的值，在子 shell 里载入：`( set -a; . ./.env; set +a; 命令 )`。不要留在当前 shell，否则以后改了 `.env`，`compose` 还会用旧值。

1. 建好各目录。数据目录和检索服务索引目录都要归 uid/gid `1000:1000`（宿主机 bind mount 会覆盖镜像里的目录权限，所以必须在宿主机上提前建好并改属主）：`mkdir -p "$GRADUS_DATA_DIR/tm-logs" "$LIBRARY_SEARCH_DATA_DIR" && chown -R 1000:1000 "$GRADUS_DATA_DIR" "$LIBRARY_SEARCH_DATA_DIR"`。
2. 在 `TM_CONFIG_DIR` 放 `model_registry.json`、`model_capabilities.json`（哪些模型能看图）和 `valves.json`。前两份可以从 [`tutor/plugin/runtime/`](../tutor/plugin/runtime/model_registry.json) 复制再改，后一份从 [`tutor/service/tm_service/`](../tutor/service/tm_service/valves.json) 复制。注册表里的 `model` 和能力表里的键要和网关里的模型名一致。
3. 把 [config.example.yaml](../deploy/prod/gomodel/config.example.yaml) 复制成 `GOMODEL_CONFIG_DIR` 里的 `config.yaml`，改成自己的供应商和模型，密钥用环境变量引用。这个容器以 uid 65532 运行：`GOMODEL_DATA_DIR` 归它，`config.yaml` 要让它能读。
4. 按 [app.conf](../deploy/prod/casdoor/conf/app.conf) 开头的说明生成 Casdoor 的配置，权限设为 600。
5. `compose` 要求必填的变量都有值，还没有的先填占位。运行 `compose config -q` 检查，再运行 `compose up -d casdoor`。
6. 接好反向代理，把它接入 `gradus-net` 网络。登录 Casdoor 换掉初始密码，并从配置里删掉 `CASDOOR_INIT_ADMIN_PASSWORD`。然后建好：
   - 组织 `gradus`；分组 `all-users`、`standard-users`、`default-standard`；角色 `admin`、`user`；模型 `model-gradus`。
   - 登录用的应用：只开 `authorization_code`，回调地址只允许 `/api/auth/oidc/callback` 和 `/api/auth/oidc/logout/callback`。再建一个写入权限用的应用。
   - 一个给健康检查用的普通账号。
7. 把真实值填回 `.env`，写入权限模型的内容：
   `compose run --rm --no-deps --entrypoint python -u 1000:1000 app -m scripts.migrate.casdoor_configure_model --apply`
8. HTTPS 在反向代理上终止时，启动前在 `$GRADUS_DATA_DIR/user/settings/auth.json` 写 `{"version": 1, "cookie_secure": true}`，文件归 uid 1000。
9. 运行 `compose up -d`，等 `compose ps` 全部 `healthy`。然后允许所有用户建自己的知识库：
   `compose exec -T app python scripts/ensure_create_library_default.py --apply`
10. 用管理员账号登录，在 `/admin/users/default-grant` 选用户默认能用的模型和知识库。没选之前，普通用户没有可用的模型。

## 可选的功能

- 少数功能要另装依赖：在 `app` 的 `environment` 里设 `DEEPTUTOR_EXTRAS`（Python 依赖组，逗号分隔）和 `DEEPTUTOR_APT_PACKAGES`（系统包），容器启动时安装，需要联网。
- 让模型运行代码：用 [Dockerfile.runner](../Dockerfile.runner) 另起一个隔离的容器，把地址填进 `DEEPTUTOR_SANDBOX_RUNNER_URL`。不要给 `app` 挂载 Docker 的 socket。
- 由后端直接提供静态界面：在 `app` 的 `environment` 里设 `GRADUS_STATIC_DIR`，填容器里放静态产物的目录。不设就不提供；目录或其中的 `index.html` 不存在时，后端拒绝启动。产物要有哪些文件，见 [static_pages.py](../deeptutor/api/static_pages.py) 开头。
- 用服务器上运行的模型：地址写 `host.docker.internal`，不写 `localhost`；Linux 上还要给 `app` 加 `extra_hosts: ["host.docker.internal:host-gateway"]`。

## 升级

网页对话协议 9.0 必须与后端一起发布；浏览器待发缓存的一次性迁移、不可自动恢复时的处理及移除条件，见[升级说明](browser-turn-v9-upgrade.md)。不要清缓存或重写服务端提交摘要。

升级涉及数据格式变更或迁移时，先完成备份。记下现在的 `GRADUS_APP_IMAGE` 和 `LIBRARY_SEARCH_IMAGE`，再改成新的，并同时换上新版本的 `compose.yaml`，因为它和镜像配套。

```bash
compose pull app tm-service   # 若 LIBRARY_SEARCH_IMAGE 没变，不必拉取或重启 library-search
compose stop app              # 避免旧的后端调用新的讲解
```

启动新后端和讲解服务前，先核对两项：

- **迁移设置文件：** 用新后端镜像先预演，再正式迁移；不迁移，后端会以 “Unmigrated settings file” 拒绝启动。命令使用本节同一套 `compose` 配置和数据挂载，脚本会备份改动的设置文件。

  ```bash
  compose run --rm --no-deps -u 1000:1000 --entrypoint python app \
    -m scripts.migrate.settings_catalog_and_tools --data-root /app/data --dry-run
  compose run --rm --no-deps -u 1000:1000 --entrypoint python app \
    -m scripts.migrate.settings_catalog_and_tools --data-root /app/data --apply
  ```

- **清理讲解服务的旧设置项：** Compose 把宿主机 `TM_CONFIG_DIR/valves.json` 挂到 `TM_VALVES_PATH=/app/config/valves.json`；不使用此挂载时，以实际 `TM_VALVES_PATH` 为准，代码默认是 `tutor/service/tm_service/valves.json`。先备份该文件，再将顶层键逐项对照新版本 [`Pipe.Valves`](../tutor/plugin/teaching_pipe.py) 的 `model_fields`，只删除模型中已不存在的键，例如 `enable_aux_models`、`planner_timeout_seconds`，不要删除仍有效的配置。模型禁止额外字段，遗留键会导致 “Extra inputs are not permitted”，服务无法启动。

上述核对和需要的数据迁移完成后，运行 `compose up -d`。

仅升级后端代码（不涉及数据迁移、也不需要为此停机备份），且 `LIBRARY_SEARCH_IMAGE` 和 `library-search` 的配置没有变化时，`compose up -d` 不会重建 `library-search` 容器，索引保持常驻热态、不会重新载入。

改了 `TM_CONFIG_DIR` 里的文件，运行 `docker restart gradus-tm-service`。

## 迁入资料库检索服务

从资料库检索服务之前的版本升级时，已有的资料库（公共库和每个账号自己的库）要迁进检索服务才能检索。[`migrate_all_libraries.py`](../scripts/migrate/migrate_all_libraries.py) 一次处理全部库，分两遍：第一遍在检索服务的镜像里把每个库发布版本的全文数据库复制到 `LIBRARY_SEARCH_DATA_DIR`，导入向量和编号；第二遍在后端镜像里把服务标签和资料编号写进各库的 `metadata.json`，再按新编号复制解析产物。脚本只写 `LIBRARY_SEARCH_DATA_DIR`、各库的 `metadata.json`（旁边留一份 `metadata.json.lss05-backup`）和 `parse_artifacts/`，不改各库的 `version-*` 目录，所以旧版本的镜像换回来还能用。日志每个库一行，只有库标签、公共或个人、各步条数和出错的步骤，没有文件名和正文。

`migrate_all_libraries.py` 的 `registry` 步骤已在导入之后、复制解析产物之前调用 `backfill_library_registry.py` 回填资料编号；已有登记表的库会跳过这一步，需单独运行回填脚本补齐未导入的原文件。

已经迁完的库（`metadata.json` 里已有标签和资料登记）不再导入，可以放心重跑；迁完后新加的资料不会被改编号。早先原地导入、库文件还留在后端目录里的库，第一遍会把它原样搬进 `LIBRARY_SEARCH_DATA_DIR`，不重新编号；目录表里记的路径在容器里找不到时，这个库报错，按报错把那个路径挂到同一位置再跑。只用 `meta.json` 写明已发布的版本；没有发布记录的版本可能是中断的构建，不用。一个库或一个账号的目录读不了、导入失败，都只记这个库失败，不影响别的库，最后一行是汇总，有失败时退出码是 1。

导入在暂存文件上做完才改成服务载入的文件名，中途被杀或断电，服务不会载入迁了一半的库；重跑时这个库的结果里 `interrupted_copy` 是 `true`，留下的暂存文件被丢掉，从版本重新复制、重新编号，中断前的那次不算导入过。后端的库文件只读：旁边有没合并的 `-wal` 或 `-journal` 时，一起复制后在副本里合并。

同一文档中，定位类型、页索引、章节和正文完全相同的段落会合并，保留内部行号最小的一条；只在暂存副本上删除其余行及对应索引。每个库的 `duplicates_removed` 只报告合并掉的条数，预演的 `passages` 和正式导入一样按合并后统计。旧脚本若已留下重复段落重新带回旧编号的服务库，重跑会明确拒绝，不自动修补，以免误改后来上传的资料；按提示从迁移前备份恢复整个检索服务数据目录，再重新运行迁移。

**迁移全程后端必须停着。** 复制前后都会比对库文件和旁边的日志，复制或预演读的过程中库文件变了、多出或少了 `-wal`/`-journal`，这个库就报“stop the backend and run the migration again”，不导入。这只能抓到复制那一刻的写入，所以停机不能省。预演结果里 `source_logs` 不为空，说明后端上次没正常退出或者还在写，先确认 `app` 已经停了。预演遇到这类库，会先把它复制到临时目录（`TMPDIR`）再读，临时目录要放得下最大的一个库。

**全文词频要不要重建：** 旧版本建索引时，每段里的每个词只记一次；现在的打分会计词频，但只对新加的书生效。不重建，旧库照样能检索，只是排序不计词频，而同一个库里新加的书计词频，两种打分混在一起。第一遍加 `--refresh-search-terms` 就在副本上一起重建，只改词变了的段，重跑不再改。合成的 33 万段课本规模库（全文库约 0.85 GB）在本机 4 核上：复制并导入约 33 秒，预演统计词频约 40 秒，重建约 70 秒；生产机器慢一些，按每个课本规模的库 3 分钟估。

**磁盘：** 副本和原库并存，第一遍预演里各库 `copied_bytes` 的合计，加上有向量的库每段约 1 KB 的向量，就是 `LIBRARY_SEARCH_DATA_DIR` 要增加的空间（上面的合成库导入后约 1.5 GB）。留出 1.5 倍余量再开始。回退期过后，旧的 `version-*` 目录可以另行清理。

下面的 `compose` 和 `$CODE` 按环境设定，命令都在 `deploy/prod` 里、载入 `.env` 的子 shell 中运行（见[第一次启动](#第一次启动)）。测试环境先放一份生产数据的副本，在副本上把整套步骤走一遍，再在生产上做。

```bash
# 测试环境
alias compose='docker compose --env-file <测试环境的 .env> -f compose.yaml -f <测试环境的覆盖文件>'
CODE=<测试环境所部署版本的代码目录>
# 生产
alias compose='docker compose --env-file .env -f compose.yaml'
CODE=<要发布的版本的代码目录>
BACKUP=<备份目录>
```

1. **停机：** `compose stop app tm-service library-search`。新版本的两个镜像先拉好，记下旧的 `GRADUS_APP_IMAGE` 和 `LIBRARY_SEARCH_IMAGE`。
2. **备份：** 脚本会写的东西都备一份。

   ```bash
   cp -a "$LIBRARY_SEARCH_DATA_DIR" "$BACKUP/library-search"
   ( cd "$GRADUS_DATA_DIR" && find knowledge_bases users/*/knowledge_bases -mindepth 2 -maxdepth 2 \
       \( -name metadata.json -o -name parse_artifacts \) | tar -cpf "$BACKUP/library-metadata.tar" -T - )
   ```

3. **第一遍预演：** 后端数据只读挂进检索服务的容器。

   ```bash
   compose run --rm --no-deps -u 1000:1000 \
     -v "$GRADUS_DATA_DIR:/srv/gradus-data:ro" -v "$CODE/scripts:/app/scripts:ro" \
     --entrypoint python library-search -m scripts.migrate.migrate_all_libraries \
     --data-dir /srv/gradus-data --store-root /var/lib/library-search \
     --steps vectors --refresh-search-terms --dry-run
   ```

   核对：没有 `failed`；有向量的库 `matched` 等于 `passages`；`copied_bytes` 合计放得下；`source_logs` 不为空的库，确认后端确实停着。
4. **第一遍正式跑：** 同一条命令去掉 `--dry-run`。失败的库修好后重跑同一条命令，其余的库会跳过或不变。
5. **第二遍预演：** 检索服务的数据只读挂进后端的容器。

   ```bash
   compose run --rm --no-deps -u 1000:1000 \
     -v "$LIBRARY_SEARCH_DATA_DIR:/var/lib/library-search:ro" \
     --entrypoint python app -m scripts.migrate.migrate_all_libraries \
     --data-dir /app/data --store-root /var/lib/library-search \
     --steps registry,parse --dry-run
   ```

   核对：每个库 `registry` 的 `documents` 等于第一遍的 `documents`，`parse` 的 `actions` 是 `write`，没有 `failed`。
6. **第二遍正式跑：** 同一条命令去掉 `--dry-run`。
7. **核对：** 第 3 步和第 5 步的预演再各跑一次，汇总里 `unchanged` 应等于 `libraries`。然后 `compose up -d`，等全部 `healthy`，查每个库的向量状态：有向量的库是 `ready`，没有的是 `disabled`。

   ```bash
   compose exec -T app python - <<'EOF'
   import json, os, pathlib, urllib.request
   data = pathlib.Path("/app/data")
   labels = []
   for path in [*data.glob("knowledge_bases/*/metadata.json"),
                *data.glob("users/*/knowledge_bases/*/metadata.json")]:
       label = json.loads(path.read_text(encoding="utf-8")).get("library_search_label")
       if label:
           labels.append(label)
   request = urllib.request.Request(
       "http://library-search:8000/internal/lib/status",
       data=json.dumps({"schema_version": "lib.status.v2", "library_ids": labels}).encode(),
       headers={"Authorization": "Bearer " + os.environ["LIBRARY_SEARCH_TOKEN"],
                "Content-Type": "application/json"},
   )
   for row in json.load(urllib.request.urlopen(request))["libraries"]:
       print(row["library_id"], row["vector_state"])
   EOF
   ```

   上线后在 `app` 容器里运行 `python scripts/library_search_smoke.py`，对每个库各检索一次；课本库加 `--require-vectors <课本库标签>`，要求有向量召回和精排分。任一库失败时脚本退出码为 1。再在界面上对每个库搜一次，都能搜到材料。
8. **回退：** 停机，换回旧的两个镜像和 `compose.yaml`，再恢复第 2 步的备份。各库的 `version-*` 目录没动过，旧版本直接读它们。新版本运行期间新加的资料只在检索服务里，回退后就没有了。

   ```bash
   compose stop app tm-service library-search
   ( cd "$GRADUS_DATA_DIR" && find knowledge_bases users/*/knowledge_bases -mindepth 2 -maxdepth 2 \
       -name parse_artifacts -exec rm -r {} + ; tar -xpf "$BACKUP/library-metadata.tar" )
   rm -rf "$LIBRARY_SEARCH_DATA_DIR" && cp -a "$BACKUP/library-search" "$LIBRARY_SEARCH_DATA_DIR"
   ```

## 备份与回退

- **Gradus 的数据：** `GRADUS_DATA_DIR` 里有账号、对话、学习记录、设置和知识库；`LIBRARY_SEARCH_DATA_DIR` 里有资料库检索服务的索引文件。里面有正在写入的 SQLite 和索引文件，完整备份时先 `compose stop app tm-service library-search`，再复制这两个目录。停止 `library-search` 会清空内存里的索引，重启后会重新载入。
- **Casdoor：** [casdoor-backup.sh](../deploy/prod/scripts/casdoor-backup.sh) 在线备份并加密，[casdoor-restore-verify.sh](../deploy/prod/scripts/casdoor-restore-verify.sh) 在另一处检查备份能不能恢复。[`deploy/prod/systemd/`](../deploy/prod/systemd/gradus-casdoor-backup.timer) 里有定时备份和故障重启的例子。
- **配置：** `.env`、`TM_CONFIG_DIR`、`GOMODEL_CONFIG_DIR`、`GOMODEL_DATA_DIR`、`CASDOOR_CONFIG_DIR`。它们含密钥或个人信息，备份也要限制权限。
- **回退：** 把 `GRADUS_APP_IMAGE`、`compose.yaml` 换回上一版；如果这次升级也改了 `LIBRARY_SEARCH_IMAGE`，必须把 `LIBRARY_SEARCH_IMAGE` 一起换回上一版，避免前后端和检索服务的接口版本对不上。然后重复升级的命令。新版本改过数据格式时，还要恢复升级前的备份。
- 不要用 `compose down -v`。

### 恢复误删的账号

删除后 30 天内，对话、学习记录和资料还在 `$GRADUS_DATA_DIR/users/<账号 ID>/`。Casdoor 里的用户也还在，只是停用了。第三方的登录凭据和权限已经清掉，要重新设。

1. 在 `$GRADUS_DATA_DIR/system/auth/deleted_accounts.json` 里按删除时间找到账号 ID，再到 Casdoor 里查这个 ID 的用户名。用户名是 `u-` 加一串十六进制的，原来的登录名里有别的字符，第 2 步填原来的登录名。带 `"removing": true` 的已经开始清除，不能恢复。
2. 用原来的 ID 和用户名重建本地账号，先是停用的。原用户名已被新账号占用时，这一步会报错，新账号不受影响：

   ```bash
   compose exec -T -u 1000:1000 app python - <用户名> <账号 ID> <<'EOF'
   import sys
   from deeptutor.multi_user.identity import save_user, set_disabled
   save_user(sys.argv[1], "!", create_only=True, user_id=sys.argv[2])
   set_disabled(sys.argv[2], True, sync_provider=False)
   EOF
   ```

3. 在 Casdoor 里把 `all-users` 和 `default-standard` 两个分组加回给这个用户。原来是管理员的，恢复后是普通用户。
4. 在 `/admin/users` 启用账号，再重设单独给过的权限。到期之后才恢复的，资料库的共享授权可能也已删除，要重新共享。

从旧备份恢复整个数据目录时，里面到期的账号启动时只做标记，至少 20 小时后的检查才清除；备份里已带 `due_since` 或 `removing` 的，一启动就可能清除。要留的，先不启动 `app`，把第 2 步的 `exec -T` 换成 `run --rm -T --no-deps --entrypoint python`，并去掉 `app` 后面的 `python`。
