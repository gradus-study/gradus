# 文风检查（离线）

按词表和统计给一段文字的“AI 味”打分，只供人参考。讲解的流程不能导入它，也不能拿分数去拦截或改写回答。不调用模型，也不联网。

在 `tutor/` 下运行，从标准输入读文字：

```bash
PYTHONPATH=scripts/style_audit python -c \
  'import json, sys; from style_scorer import ai_taste_l12; print(json.dumps(ai_taste_l12(sys.stdin.read(), "default", "scripts/style_audit"), ensure_ascii=False, indent=2))'
```

先看 `rules_loaded` 和 `load_error`，确认规则已载入，再看 `score`、`flags`、`gray` 和 `fail`。
