# 资料库检索服务

这个独立程序属于证据上下文。当前只提供健康检查和受令牌保护的状态接口；后续任务会添加存储、检索与写入行为。HTTP 接口以仓库根目录的 `contracts/CONTRACTS.md` 中 `lib.*` 约定为准。

## 目录

| 路径 | 内容 |
|---|---|
| `app.py` | FastAPI 应用与 HTTP 入口 |
| `config.py` | 运维环境配置及启动校验 |
| `runner.py` | FAISS、SQLite 等阻塞调用的线程池入口 |
| `contracts.py` | 由服务导出的 Pydantic 契约模型 |
| `storage/` | 唯一允许访问 SQLite 的层 |

## 运行

使用 Python 3.14（带 GIL）和本目录固定运行依赖。开发与测试环境另外安装 `requirements/library-search-service-dev.txt`。设置 `LIBRARY_SEARCH_TOKEN` 后运行：

```bash
uvicorn library_search_service.app:app --host 0.0.0.0 --port 8000
```

`LIBRARY_SEARCH_TOKEN` 必须配置。`LIBRARY_SEARCH_WORKER_THREADS` 默认 `4`，`LIBRARY_SEARCH_OMP_THREADS` 默认 `1`；二者是运维配置，必须为正整数。默认值是压测前的临时值，后续负载测试确定正式值。FAISS/OpenMP 和 SQLite 阻塞调用走线程池；外部 HTTP 调用应直接异步等待。

## 测试

```bash
python -m pytest -q --confcutdir=tests/library_search_service tests/library_search_service
python -m pytest -q --noconftest tests/checks/test_library_service_boundaries.py
python library_search_service/export_contracts.py --check
```

容器从仓库根目录构建：`podman build -f library_search_service/Dockerfile -t gradus-lss:dev .`。
