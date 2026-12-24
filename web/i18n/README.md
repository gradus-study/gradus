# 界面语言和回答语言

两个设置互相独立：

- **界面语言**（`language`）：页面上的文字。只有英文 `en`、简体中文 `zh` 和日文 `ja`，繁体中文的代码按 `zh` 处理。
- **回答语言**（`response_language`）：模型用什么语言回答，范围更大，列在 `deeptutor/core/response_languages.py`。

加了界面语言，模型不会因此改用它回答；反过来也一样。

## 文字在哪

| 内容 | 位置 |
|---|---|
| 界面文字 | `web/locales/<代码>/app.json`、`common.json` |
| 语言列表和代码归一 | `web/i18n/languages.ts` |
| 日期和时间格式 | `web/lib/datetime.ts` |
| 回答语言的选项 | `web/features/settings/store/response-language-options.ts` |
| 后端给界面看的文字 | `deeptutor/services/i18n.py` |
| 要求模型用某种语言 | `deeptutor/services/prompt/language.py` |

缺翻译时显示英文，不报错。

## 规则

- 键多数就是英文原文，按整句查找，不按点号拆开。三种语言的键要齐全，`{{占位符}}` 一字不改。
- 组件里不写 `{ en, zh }` 对照表，也不写 `zh ? "…" : "…"`，一律用 `t()`。
- 产品名、模型名、供应商名、代码标识和 `https://` 这类占位不翻译。
- 供应商返回的错误原样显示。
- 先补齐文字和后端，再把语言加进选项，否则选了也只看到英文。

## 加一种界面语言

1. `web/i18n/languages.ts` 加代码和归一规则，`web/i18n/init.ts` 加载它，`web/lib/datetime.ts` 加地区格式。
2. 建 `web/locales/<代码>/`，补齐全部键和复数形式；每种语言的文件里加 `language.<名字>`。
3. 后端：`deeptutor/services/settings/interface_settings.py`、`deeptutor/services/config/launch_settings.py`、`deeptutor/services/config/settings_spec.py` 和 `deeptutor/services/i18n.py`。
4. 重新生成接口类型：`python scripts/export_frontend_contracts.py`，再 `npm --prefix web run contracts:generate`。
5. 在 `tests/i18n/` 加测试，然后运行 `npm run i18n:check`、`npm run typecheck` 和 `python -m pytest tests/i18n`。

加回答语言，改 `deeptutor/core/response_languages.py`、`deeptutor/services/prompt/language.py`、`web/i18n/languages.ts`、`web/context/app-shell-storage.ts` 和上表的选项文件。
