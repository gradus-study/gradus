# workspace

这个包只保留模型读写文件的运行时工作区服务。账号默认路径、默认作用域和
工作区路径服务归 `deeptutor.multi_user.paths`；账号权限下的资源收窄归
`deeptutor.access.resources`。

运行时工作区仍使用账号默认的 `user/workspace/` 路径，不改变现有文件布局、
访问权限或生成文件的行为。工作区运行时实现见 `service.py`，执行边界见
`execution.py`。
