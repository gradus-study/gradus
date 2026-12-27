# 自己部署 Gradus

写给要在一台服务器上部署的人。配置都在 [`deploy/prod/`](../deploy/prod/compose.yaml)，在自己电脑上开发见 [development.md](development.md)。

## 需要什么

- 一台 Linux 服务器，装有 Docker 和 Docker Compose。各容器的内存上限合计约 4.75 GB，`compose.yaml` 按 4 核 8 GB 的机器设定。
- 两个域名，一个给 Gradus，一个给登录服务 Casdoor；再加一个终止 HTTPS 的反向代理。[Caddyfile.snippet](../deploy/prod/Caddyfile.snippet) 是 Caddy 的写法。
- 模型供应商的密钥。讲解的模型调用默认经过网关 GoModel。

| 容器 | 做什么 |
|---|---|
| `app` | 界面和后端，只在 `GRADUS_WEB_PORT` 上开端口 |
| `tm-service` | 讲解 |
| `gomodel` | 模型网关 |
| `casdoor` | 账号和权限，不开端口，经反向代理访问 |
| `searxng`、`bridge` | 旧版本的网页搜索，现在的 `app` 不用；`app` 的 `depends_on` 仍等 `bridge` 健康，所以要一起启动 |

## 镜像

`app` 和 `tm-service` 用同一个镜像，由根目录的 [Dockerfile](../Dockerfile) 构建，所以两边的接口版本总是一致。

- 自己构建：在根目录运行 `docker build --target production -t gradus:local .`，把 `GRADUS_APP_IMAGE` 设成 `gradus:local`。
- 用 GitHub 构建：推送 `gradus-v<版本>` 标签，`Release app image` 就会构建并发布。标签只有组织 Owner 能建。版本号要和 `deeptutor/gradus_version.py` 的 `PRODUCT_VERSION` 一致。镜像推到仓库所有者的 GHCR，运行结果的摘要里有带 digest 的完整引用；`GRADUS_APP_IMAGE` 填它，内容就不会变。

## 环境变量

服务器上放整个 `deploy/` 目录，`bridge` 的镜像在启动时从里面构建。

`cd deploy/prod && cp .env.example .env && chmod 600 .env`，再填值。全部名字见 [.env.example](../deploy/prod/.env.example)，不要提交 `.env`。

| 变量 | 用途 |
|---|---|
| `GRADUS_APP_IMAGE` | 上面的镜像 |
| `GRADUS_DATA_DIR`、`TM_CONFIG_DIR`、`GOMODEL_DATA_DIR`、`GOMODEL_CONFIG_DIR`、`CASDOOR_DATA_DIR`、`CASDOOR_CONFIG_DIR` | 服务器上的目录，写绝对路径 |
| `GRADUS_WEB_BIND`、`GRADUS_WEB_PORT` | 界面监听的地址和端口，默认只监听本机 |
| `TM_SERVICE_TOKEN`、`TM_RETRIEVAL_SECRET`、`TM_RETRIEVAL_TOKEN` | 后端和讲解之间的凭据，各自随机生成，互不相同，至少 16 个字符 |
| `GRADUS_SESSION_SIGNING_KEY` | 给登录凭证签名，至少 32 个随机字节；换掉后所有人要重新登录 |
| `GRADUS_BROWSER_ORIGINS` | 用户访问的网址，如 `https://gradus.example.com`；别的来源会被拒绝 |
| `GRADUS_OIDC_REDIRECT_URI`、`GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI`、`GRADUS_OIDC_STATE_KEY` | 登录和退出后回到的地址，以及登录过程的加密密钥 |
| `CASDOOR_PUBLIC_URL`、`CASDOOR_APPLICATION`、`CASDOOR_CLIENT_ID`、`CASDOOR_CLIENT_SECRET` | Casdoor 的网址，和 Gradus 登录用的应用 |
| `CASDOOR_PROVISION_APPLICATION`、`CASDOOR_PROVISION_CLIENT_ID`、`CASDOOR_PROVISION_CLIENT_SECRET` | 另一个 Casdoor 应用，只用来写入账号和权限 |
| `CASDOOR_READINESS_USER_ID` | 健康检查读取的普通账号的 ID |
| `CASDOOR_INIT_ADMIN_PASSWORD` | Casdoor 管理员的初始密码，只在第一次启动时用 |
| `GOMODEL_MASTER_KEY`、`GOMODEL_API_KEY` | 网关的管理密钥；讲解和知识库检索调用网关的密钥 |
| 供应商密钥 | 传给网关，名字见 `compose.yaml` 里 `gomodel` 的 `environment`，只填用到的 |
| `OPENROUTER_API_KEY` | 判断检索结果是否相关的模型 |
| `EXA_API_KEY`、`TAVILY_API_KEY` | 网页搜索，都不填就没有；每月上限用 `GRADUS_EXA_MONTHLY_USD`、`GRADUS_TAVILY_MONTHLY_CREDITS` 改 |
| `SEARXNG_SECRET`、`BRIDGE_JEV_API_KEY` | `searxng` 和 `bridge` 启动时必须有值 |

容器内的端口、跨域来源、`cookie_secure` 这类设置，以 `$GRADUS_DATA_DIR/user/settings/` 里的 JSON 为准，写成环境变量不起作用。

## 第一次启动

下面的 `compose` 指 `docker compose --env-file .env -f compose.yaml`，在 `deploy/prod` 里运行。第 1、4 步的命令要用到 `.env` 里的值，在子 shell 里载入：`( set -a; . ./.env; set +a; 命令 )`。不要留在当前 shell，否则以后改了 `.env`，`compose` 还会用旧值。

1. 建好各目录。数据目录要归 uid 1000：`mkdir -p "$GRADUS_DATA_DIR/tm-logs" && chown -R 1000:1000 "$GRADUS_DATA_DIR"`。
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

先备份，记下现在的 `GRADUS_APP_IMAGE`，再改成新的。同时换上新版本的 `compose.yaml`，因为它和镜像配套。

```bash
compose pull app tm-service   # 自己构建的镜像跳过这一步
compose stop app              # 避免旧的后端调用新的讲解
compose up -d
```

改了 `TM_CONFIG_DIR` 里的文件，运行 `docker restart gradus-tm-service`。

## 备份与回退

- **Gradus 的数据：** `GRADUS_DATA_DIR` 里有账号、对话、学习记录、设置和知识库。里面有正在写入的 SQLite 文件，先 `compose stop app tm-service`，再复制整个目录。
- **Casdoor：** [casdoor-backup.sh](../deploy/prod/scripts/casdoor-backup.sh) 在线备份并加密，[casdoor-restore-verify.sh](../deploy/prod/scripts/casdoor-restore-verify.sh) 在另一处检查备份能不能恢复。[`deploy/prod/systemd/`](../deploy/prod/systemd/gradus-casdoor-backup.timer) 里有定时备份和故障重启的例子。
- **配置：** `.env`、`TM_CONFIG_DIR`、`GOMODEL_CONFIG_DIR`、`GOMODEL_DATA_DIR`、`CASDOOR_CONFIG_DIR`。它们含密钥或个人信息，备份也要限制权限。
- **回退：** 把 `GRADUS_APP_IMAGE` 和 `compose.yaml` 一起换回上一版，重复升级的命令。新版本改过数据格式时，还要恢复升级前的备份。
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
