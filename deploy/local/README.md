# 本地登录

在自己电脑上登录用的 Casdoor。登录和权限检查与服务器上走同一条路，没有跳过登录的开关；只有账号是脚本备好的。

在仓库根目录运行 `python scripts/dev_setup.py`，再按它打印的命令启动后端和前端。

| 文件 | 内容 |
|---|---|
| `compose.yaml` | Casdoor 容器，只监听 127.0.0.1 |
| `casdoor/app.conf` | Casdoor 的配置，不含地址和密码 |
| `casdoor/init_data.template.json` | 第一次启动时导入的组织、应用、分组、角色和账号，密钥留空位 |

生成的东西都不入库：密码和密钥在 `.env.local`（只有自己能读），账号导入文件和应用数据在 `.local/dev/`，Casdoor 的数据库在名为 `gradus-dev-…` 的卷里。每个工作树各有一套，互不影响。

再次运行会沿用已有的密码和端口，不改你自己加进 `.env.local` 的行。

## 换端口

端口只在第一次运行时定。已经运行过，先清空重来。

```bash
python scripts/dev_setup.py --casdoor-port 8102 --web-port 3882 --api-port 8101
```

## 清空重来

会删掉本地账号和本地的全部应用数据。

```bash
docker compose --env-file .env.local -f deploy/local/compose.yaml down -v
rm -rf .env.local .local/dev
```

## 什么时候会拒绝运行

- `CASDOOR_PUBLIC_URL` 或 `CASDOOR_INTERNAL_URL` 已经设成别的地址。脚本会建账号、写权限，不能动别处的 Casdoor。
- 数据目录里已经有别的账号。本地数据不和真实数据放在一起。
