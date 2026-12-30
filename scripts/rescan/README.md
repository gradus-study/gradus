# OCR 供应商结果转换与一致性检查

将第三方 OCR 供应商（PaddleOCR-VL、MinerU VLM）的原始识别结果转换为 `ocr_pages.json` v2 格式、归档原始响应，并运行一致性门禁检查。不访问网络，也不需要 API 密钥。

## 目录结构

| 文件 | 职责 |
|---|---|
| `geometry.py` | 旋转与未旋转坐标系之间的点和边框转换 |
| `vendors/__main__.py` | 命令行入口：`python -m scripts.rescan.vendors {gate,convert}` |
| `vendors/archive.py` | 将原始供应商响应归档到 `<out>/raw/vendor/pNNNN.<engine>.json` |
| `vendors/base.py` | 转换器基类、结构化输出校验与坐标规整 |
| `vendors/paddle.py` | PaddleOCR-VL（AI Studio JSONL）结果转换器 |
| `vendors/mineru.py` | MinerU VLM 结果目录转换器 |

## 常用命令

```bash
# 校验 ocr_pages.json 一致性（0 通过，1 有错误，2 文件不可读或参数错误）
python -m scripts.rescan.vendors gate <OCR_PAGES.json> [--entry-dir DIR] [--page-count N] [--lenient] [--json]

# 转换 PaddleOCR-VL 结果（默认 dry run；加 --out 后写入 <out>/ocr_pages.json 与 <out>/raw/vendor/）
python -m scripts.rescan.vendors convert paddle --result <JOB.jsonl> [--page-map 0,1,..] [--pdf SRC.pdf] [--out DIR]

# 转换 MinerU VLM 结果目录
python -m scripts.rescan.vendors convert mineru --result-dir <DIR> [--page-map 0,1,..] [--out DIR]
```
