# Learning Echo 插件

第三方插件的例子，也是测试用的素材。它有一个工具、一个能力、一个接口和一个静态页面，没有 Python 依赖。插件的规则见 [plugins](../../../../deeptutor/plugins/README.md)。

| 文件 | 内容 |
|---|---|
| [deeptutor.plugin.json](learning_echo/deeptutor.plugin.json) | 身份、权限和扩展的声明 |
| [worker.py](learning_echo/worker.py) | 处理请求，流式输出 |
| [frontend/page.json](learning_echo/frontend/page.json) | 页面用到的全部文件 |
| [pyproject.toml](pyproject.toml) | 打包 |

在仓库根目录构建，再由管理员安装、审批和启用。先在没有学生数据的部署上试。

```bash
python -m pip wheel --no-deps -w dist/plugins tests/fixtures/plugins/learning_echo
```

改了它，运行 `python -m pytest tests/plugins/test_runtime.py tests/api/test_plugins_router.py`。
