<!-- Modified by the Gradus project, 2026. -->
# 实验性的 TypeScript 对话引擎

把对话的循环、模型调用、流式解析、历史压缩和工具调度放进一个 Node 子进程。登录、保存、权限、文件和其余工具仍在 Python。默认不用它。

| `DEEPTUTOR_CHAT_ENGINE` | 怎么跑 |
|---|---|
| `python`（默认） | 全部在 Python |
| `typescript` | 只有循环在 Node，模型、上下文和工具在 Python |
| `typescript-native` | 支持的供应商全部在 Node，其余走 Python |

换引擎只要改变量再重启，数据不用迁移。没有编译好或子进程坏了会直接报错，不会改用 Python 把同一轮再跑一遍。

```bash
cd packages/chat-engine && npm ci && npm test    # 需要 Node 22；没有运行时依赖
cd ../.. && DEEPTUTOR_CHAT_ENGINE=typescript-native python -m deeptutor.api.run_server
```

`DEEPTUTOR_NODE_EXECUTABLE` 指定用哪个 Node。它没有放进 Python 的安装包，只能从源码运行。

## 代码在哪

| 位置 | 内容 |
|---|---|
| `src/core/` | 循环和状态，不做输入输出 |
| `src/native/` | 一轮的生命周期 |
| `src/context/` | 历史、摘要和长度预算 |
| `src/providers/` | HTTP、流式解析、并发上限 |
| `src/tools/` | 工具调度，和少数在 Node 里实现的工具 |
| `src/transport/` | 和 Python 之间的管道 |
| `deeptutor/runtime/ts_engine/` | 启动子进程，决定哪些供应商走 Node |
| `deeptutor/agents/loop/native_*.py` | 给 Node 的初始数据、权限和工具 |

## 边界

- 走 Node 的只有单个密钥、兼容 OpenAI 的 Chat Completions。Responses、Azure、OAuth、多密钥，以及自定义代理或证书都走 Python。发请求前就定下来，结果里的 `compatibility_reason` 写明原因。
- 工作区根目录、技能和资料 ID 由 Python 给定，不取模型写的值。
- 管道里有提示词、密钥和结果，不能写进日志。子进程只拿到很少的环境变量。
- 模型输出被截断时，这一批工具一个都不执行。
- 已经输出一部分的回答不自动重试。
- 工具做完就先存进度再通知界面；给模型的历史仍按原来的顺序。
- 子进程退出时，正在跑的轮次算失败，不会从断点接着跑。没做完的工具记成“结果未知”。
- 摘要失败时不移动历史的截断位置。长度按字符估算，不是精确的 token 数，计费看供应商返回的用量。
- 每个事件循环一个子进程，最多 128 轮同时进行，空闲 30 秒后退出。

## 测试

改了它，除了 `npm test`，还要跑 Python 这边的，CI 不跑这一组：

```bash
DEEPTUTOR_CHAT_ENGINE=typescript python -m pytest -q tests/agents/chat tests/capabilities/test_mastery_loop_pipeline.py
python -m pytest -q tests/runtime/test_native_engine.py tests/api/test_router_loader.py
```
