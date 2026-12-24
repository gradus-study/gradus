# access

账号和权限的唯一入口。业务代码用 `check`、`require`、`list_visible` 判断，不直接调用 Casdoor，也不看角色，由 `pyproject.toml` 里“Access checks only through deeptutor.access”检查。

| 文件 | 内容 |
|---|---|
| `account.py` | 当前是谁 |
| `entry.py` | 判断权限的入口 |
| `casdoor_*.py` | 请求 Casdoor，把资源和授权换成它的写法 |
| `provisioning.py` | 唯一能写 Casdoor 的地方，每次写入都有审计 |
| `account_reconciliation.py` | 每 5 分钟核对一次账号，在别处停用的也会退出登录 |
| `streams.py` | 停用或退出后，断开还开着的连接 |

## 规则

- **查不到就拒绝。** 没有登录身份、Casdoor 出错或超时，都算没有权限；列表返回空，不返回一部分。没有备用账号，也不缓存判断结果。一次操作最多 3 秒。
- 登录名和邮箱不是身份，只认固定的 `user_id`。
- 自己的对话、笔记和资料库靠存储隔离，不往 Casdoor 写规则。Casdoor 只管角色、共享和分配的资源、默认权限。
- 默认权限给分组，个人的增减用单独的允许或拒绝。只要有一条拒绝，就是拒绝。
- 管理员的权力也是写明的规则，不能在代码里见到管理员就放行。
- 共享资料库要同时满足两条，学生才看得到：Casdoor 允许，并且本地的 `visible_to_students` 明确是 `true`。公开时先写权限再改本地，隐藏时先改本地再撤权限。

## 登录

- 用 Casdoor 登录后，后端发自己的登录凭证，里面只有 `user_id`，没有角色和权限。会话存在 `data/system/account/sessions.db`，退出后立刻失效。
- 用了一半有效期会自动续，从登录算起最多 180 天。
- 用 Cookie 的写请求和 WebSocket 都检查来源网址，允许的在 `GRADUS_BROWSER_ORIGINS`。
- 停用账号按顺序做：先在本地停用，再到 Casdoor 停用，最后断开连接。

## Casdoor 4.34.0 的几个坑

- 停用的用户，`enforce` 仍会回答允许，所以必须先查账号状态。
- 请求要带 `modelId`，返回的是每个模型一个结果。条数对不上、为空或不是布尔值，都按拒绝处理。
- 一条权限只放一个资源，否则资源和操作会两两组合，多给权限。
- 创建角色要写明 `isEnabled: true`，不写就是停用。分组成员存在用户的 `groups` 上，写在分组上不会保存。
- 用户名只能用字母、数字、`_` 和 `-`，其他登录名由后端换成 `u-<十六进制>`。
- `/api/health` 在数据库锁住时仍返回 200，健康检查要真的读一个账号。
- 应用的凭据没有只读的，所以写入用另一套凭据，只在 `provisioning.py` 里用。
