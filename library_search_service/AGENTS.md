# 资料库检索服务

本目录是证据上下文中的独立异步 HTTP 程序，负责以后承接资料库检索、精排和索引读写。它不负责账号授权、文件路径解析或后端业务流程；调用方只能通过 `lib.*` HTTP 契约交互。

入口是 `app.py`，环境配置在 `config.py`，阻塞的原生计算和存储调用经 `runner.py` 交给有界线程池。SQLite 只允许出现在 `storage/`。不要在契约模型模块导入 FAISS：后端会在不同 Python 运行时中导入这些模型。

目录和运行、测试命令见 [README.md](README.md)。业务规则见 [证据规则](../docs/rules/evidence.md) 和 [服务任务单](../docs/tasks/library-search-service.md)。
