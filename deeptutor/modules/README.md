# modules

后端按功能分成几个包，可以单独构建成 wheel。这里登记每个包有什么，并负责装卸和开关。

`manifests/*.json` 是唯一的清单。每份写明这个包的代码路径、依赖、能力、工具、接口、权限要求、页面入口和后台服务。路径重叠时，更长的优先。

| 模块 | 内容 |
|---|---|
| `core` | 轮次、对话、共用工具、SDK、设置、可视化工具 |
| `server`、`web` | 接口和登录；打包好的界面 |
| `knowledge`、`parsing` | 资料库；文档解析 |
| `mastery` | 学务 |
| `questions`、`research`、`co-writer`、`calendar` | 题目、深度研究、笔记、日历 |
| `providers` | 可选的模型供应商 SDK |

## 规则

- 源码环境里所有模块都在。改了清单的依赖，运行 `python scripts/sync_module_requirements.py` 重新生成 `requirements/`。
- “已安装”“已启用”“可用”是三种状态，`GET /api/modules` 分别列出。启用了模块不等于有权限。
- 没装或停用的模块，它的代码不会被导入，接口和入口也不出现。`core` 不能停用或卸载。
- 还有启用中的模块依赖它时，不能停用；还有已安装的模块依赖它时，不能卸载。
- 开关状态在 `data/system/modules.json`，对整个部署生效，不分用户。
- 装卸前先停掉后端。运行中的后端占着环境锁，装卸要独占它。直接用 `pip` 装卸绕过了这把锁。
- 安装失败会撤掉这次新装的包。卸载只删代码，用户的数据和共用的依赖都保留。

## 构建和检查

```bash
python scripts/sync_module_requirements.py --check
python -m pytest tests/modules tests/test_packaging_metadata.py
python scripts/build_modules.py --output dist/modules
python scripts/check_module_install.py --wheelhouse dist/modules --extended
```

最后一条会建一个临时环境，试装、运行、卸载和重装。CI 只构建 wheel，不跑这一条，改了装卸逻辑要自己跑。
