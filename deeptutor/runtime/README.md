# runtime

一轮对话怎么执行。整体流程见 [架构](../../docs/architecture.md)。

| 位置 | 内容 |
|---|---|
| `turn_engine.py`、`orchestrator.py` | 执行一轮，按请求选能力 |
| `registry/`、`bootstrap/`、`capability_catalog.py` | 工具和能力的登记 |
| `stream_bus.py` | 一轮之内的事件流 |
| `coordination/` | 多个后端进程之间的占用、通知和恢复 |
| `isolated_worker.py`、`worker_process.py` | 在短命的子进程里解析文件 |
| `home.py` | 数据目录在哪 |
| `ts_engine/` | 实验性的 TypeScript 引擎，见 [chat-engine](../../packages/chat-engine/README.md) |

登记表只放轻量描述，用到时才导入实现。查看有哪些工具时，不能把没用到的供应商、解析器或可选模块一起导入。

## 在子进程里解析文件

学生的 PDF、Office 文件和书，都在子进程里读：对话附件、资料库文件、导入的笔记和题目。解析库占的内存在长期运行的进程里收不回来，子进程退出就还了；文件把解析器弄崩，也不影响后端。

- 子进程超时、崩溃或内存不够时，不在后端进程里重试。
- 只有解析器正常跑完并说文件坏了，才告诉学生“文件损坏”。被停掉或排不上队，要照实说明，并让学生重试。
- 同时运行的个数由 `DEEPTUTOR_ISOLATED_WORKERS` 定，默认 2，LibreOffice 转换也占名额。每个子进程最多 640 MB，LibreOffice 最多 1 GB（`deeptutor/utils/process_limits.py`）。加个数时要一起加大容器内存。
- 取消和超时都要先停掉整个进程组，再返回。
- 大 PDF 传路径，不传内容，免得每个进程各复制一份。
- 参数和结果用 pickle 传，只能由后端代码指定要运行的函数，不能接受请求里来的。这层隔离管内存和崩溃，不是防恶意代码的沙箱。
