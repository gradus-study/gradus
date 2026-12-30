# Modified by the Gradus project, 2026.
"""Small runtime i18n helper for backend-facing user messages."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any


def _parse_language(language: str | None) -> str:
    raw = (language or "en").strip().lower()
    if raw.startswith("zh") or raw in {"cn", "chinese"}:
        return "zh"
    if raw.replace("_", "-").split("-", 1)[0] in {"ja", "jp", "japanese"}:
        return "ja"
    return "en"


_MESSAGES: dict[str, dict[str, str]] = {
    "ja": {
        "library.metadata_read_failed": "資料ライブラリのメタデータを読み取れませんでした。もう一度お試しください。続く場合は管理者にお問い合わせください。",
        "academic.course_ask": "コース「{name}」（{discipline}）を作成しますか？",
        "academic.course_elsewhere": "この会話は「{name}」のままです。",
        "academic.course_header": "コース作成",
        "academic.course_here": "この会話はこのコースに入ります。",
        "academic.course_no": "今は作らない",
        "academic.course_yes": "このコースを作る",
        "academic.about_me_offer_ask": "「私について」の下書きを一緒に作りますか？",
        "academic.about_me_offer_header": "「私について」の下書き",
        "academic.about_me_offer_no": "今はしない",
        "academic.about_me_offer_yes": "はい、手伝って",
        "academic.about_me_draft_body": "呼び方：{address}\n\n私について：\n{free_text}",
        "academic.about_me_no_address": "（未記入）",
        "academic.about_me_no_free_text": "（未記入）",
        "academic.about_me_draft_header": "「私について」を保存",
        "academic.about_me_not_now": "保存しない",
        "academic.about_me_save": "保存する",
        "academic.discipline.math": "数学",
        "academic.discipline.cs": "コンピュータサイエンス",
        "academic.discipline.engineering": "工学",
        "academic.discipline.physics": "物理",
        "academic.discipline.chemistry": "化学",
        "academic.discipline.medical": "医学",
        "academic.discipline.other": "その他",
        "academic.outline_ask": "「{name}」の学習内容の一覧です。知識項目は全部で {count} 個です。",
        "academic.outline_header": "学習内容",
        "academic.outline_no": "今は使わない",
        "academic.outline_yes": "この内容で決める",
        "api.content_required": "内容は必須です",
        "api.page_outdated": "ページが更新されました。再読み込みしてください。",
        "api.access_busy": "一時的に接続できません。少し待ってからもう一度お試しください。",
        "api.conversation_busy": "この会話では回答を生成中です。終わってからもう一度お試しください。",
        "api.conversation_changed": "この会話には別の画面で追加された内容があります。最新の内容を表示しましたので、確認してからもう一度お試しください。",
        "api.connection_failed": "接続に失敗しました。もう一度お試しください。（番号：{reference}）",
        "api.internal_error": "サーバーでエラーが発生しました。もう一度お試しください。（番号：{reference}）",
        "api.invalid_channels_config": "チャンネル設定が無効です",
        "api.persona_already_exists": "ペルソナは既に存在します：{name}",
        "api.persona_name_required": "ペルソナ名は必須です",
        "api.persona_not_found": "ペルソナが見つかりません：{name}",
        "api.soul_already_exists": "Soul '{name}' は既に存在します",
        "api.soul_content_empty": "カスタム soul の内容が空です",
        "api.soul_library_not_found": "ライブラリに soul '{name}' が見つかりません",
        "api.soul_not_found": "Soul が見つかりません",
        "api.tool_not_found": "ツール '{name}' が見つかりません",
        "api.turn_not_started": "回答を開始できませんでした。しばらくしてからもう一度お試しください。",
        "api.upload_invalid": "ファイルを受け取れませんでした。もう一度追加してください。",
        "api.upload_too_large": "ファイルが大きすぎます。この形式の上限は {limit} MB です。",
        "api.upload_quota_exceeded": "未送信のファイルが上限（{limit} MB または 200 件）に達しました。送信するか削除してからもう一度お試しください。",
        "api.upload_storage_full": "サーバーの空き容量が不足しています。しばらくしてからもう一度お試しください。",
        "api.attachment_unavailable": "このファイルは使えなくなりました。もう一度追加してください。",
        "api.attachment_size_exceeded": "1 件のメッセージに添付できる新しいファイルは合計 {limit} MB までです。",
        "file.edit_failed": "{path} を変更できませんでした。もう一度お試しください。（番号：{reference}）",
        "file.list_failed": "{path} の一覧を取得できませんでした。もう一度お試しください。（番号：{reference}）",
        "file.not_found": "{path} が見つかりません。名前を確認するか、ファイルをもう一度追加してください。",
        "file.outside": "この会話のワークスペース内のファイルだけを使えます。ファイルを会話に追加してからもう一度お試しください。",
        "file.read_failed": "{path} を読み取れませんでした。もう一度お試しください。（番号：{reference}）",
        "file.write_failed": "{path} を保存できませんでした。もう一度お試しください。（番号：{reference}）",
        "lesson.empty": "解説サービスから回答が返りませんでした。もう一度お試しください。",
        "lesson.interrupted": "解説が途中で中断されました。もう一度お試しください。",
        "lesson.not_configured": "解説サービスを利用できません。管理者に連絡してください。",
        "lesson.timeout": "解説の応答がタイムアウトしました。しばらくしてからもう一度お試しください。",
        "lesson.unreachable": "解説サービスに接続できません。しばらくしてからもう一度お試しください。",
        "mcp.call_failed": "外部ツール「{server}」の実行に失敗しました。もう一度お試しください。（番号：{reference}）",
        "mcp.connection_lost": "外部ツール「{server}」との接続が切れました。もう一度試すか、設定で接続を確認してください。",
        "mcp.not_connected": "外部ツール「{server}」に接続されていません。設定で接続を確認してください。",
        "mcp.call_cancelled": "外部ツール「{server}」の実行が中断されました。もう一度お試しください。",
        "mcp.call_disabled": "外部ツール「{server}」のこの機能は無効になっています。必要な場合は設定を確認してください。",
        "mcp.call_timeout": "外部ツール「{server}」の応答がタイムアウトしました。しばらくしてからもう一度お試しください。",
        "mcp.configure_command_or_url": "サーバー {name!r}：コマンド（stdio）か URL を設定してください。",
        "mcp.configure_before_testing": "テスト前にコマンド（stdio）か URL を設定してください。",
        "mcp.server_error": "サーバー {name!r}：{error}",
        "mcp.settings_unreadable": "MCP の設定ファイルを読み取れませんでした。空の設定として扱いました。",
        "mcp.server_missing": "リストにサーバー {name!r} がありません。",
        "mcp.not_oauth": "このサーバーは OAuth を使用しません。認証情報を入力してください。",
        "mcp.oauth_callback_incomplete": "認証応答が不完全です。",
        "mcp.oauth_callback_unknown": "この認証は期限切れか完了済みです。やり直してください。",
        "mcp.oauth_done": "認証が完了しました。このタブを閉じてください。",
        "mcp.oauth_failed": "認証に失敗しました。",
        "mcp.catalog_entry_missing": "カタログに MCP サービス {id!r} がありません。",
        "mcp.entry_admin_only": "このサービスはローカルコマンドで実行され、管理者のみ追加できます。",
        "mcp.tool_not_available": (
            "このツールは現在の会話では使用できません。"
            "プロンプトに記載されたツールのみ呼び出せます。"
        ),
        "model.not_configured": "利用できるモデルがまだ設定されていません。管理者に連絡してください。",
        "model.auth": "モデルサービスにアクセスを拒否されました。別のモデルを選ぶか、管理者に連絡してください。",
        "model.selection_denied": "このモデルは利用を許可されていません。別のモデルを選ぶか、管理者に連絡してください。",
        "model.no_model": "利用できるモデルがまだありません。管理者に連絡してください。",
        "model.quota": "モデルサービスの利用枠を使い切りました。別のモデルを選ぶか、管理者に連絡してください。",
        "model.rate_limited": "モデルサービスがリクエストを制限しています。しばらくしてからもう一度お試しください。",
        "model.timeout": "応答がタイムアウトしました。しばらくしてからもう一度お試しください。",
        "model.not_found": "このモデルは利用できません。別のモデルを選ぶか、管理者に連絡してください。",
        "model.too_long": "内容がモデルで処理できる長さを超えています。短くするか、新しい会話でもう一度お試しください。",
        "model.filtered": "内容がモデルサービスの審査を通りませんでした。修正してからもう一度お試しください。",
        "model.unavailable": "モデルサービスに接続できません。もう一度お試しください。",
        "model.interrupted": "モデルサービスが今回の回答を中断しました。もう一度お試しください。",
        "model.other": "モデルサービスがエラーを返しました。もう一度試すか、別のモデルを選んでください。（番号：{reference}）",
        "tool.github_failed": "GitHub から情報を取得できませんでした。リポジトリ名や番号を確認するか、しばらくしてからもう一度お試しください。",
        "tool.library_needs_reindex": "この資料は索引を作り直すまで検索できません。ナレッジベースで索引を再作成してください。",
        "tool.library_search_failed": "資料を検索できませんでした。もう一度お試しください。（番号：{reference}）",
        "tool.library_failed": "接続中のライブラリ「{library}」の操作に失敗しました。もう一度お試しください。（番号：{reference}）",
        "tool.library_limited": "ライブラリ「{library}」がリクエストを制限しています。しばらくしてからもう一度お試しください。",
        "tool.library_rejected": "ライブラリ「{library}」にアクセスを拒否されました。ナレッジベースで認証情報を確認してください。",
        "tool.question_bank_failed": "問題集の操作に失敗しました。もう一度お試しください。（番号：{reference}）",
        "tool.research_failed": "論文またはコードの資料を取得できませんでした。しばらくしてからもう一度お試しください。（番号：{reference}）",
        "tool.setting_failed": "設定を保存できませんでした。もう一度お試しください。（番号：{reference}）",
        "tool.source_page_failed": "資料のページや図を開けませんでした。もう一度試すか、別のページを指定してください。（番号：{reference}）",
        "tool.failed": "{tool} 実行に失敗しました（番号：{reference}）",
        "tool.timeout": "{tool} タイムアウトしました",
        "turn.academic_rounds_spent": "今回の作業はステップ数の上限に達しました。終わっていない部分があれば、「続けて」と送ってください。",
        "turn.academic_time_limit": "今回の作業は時間の上限に達したため、途中で止まりました。もう一度お試しください。",
        "turn.tools_unavailable": "今回はツールを利用できません。しばらくしてからもう一度お試しください。",
        "turn.course_unavailable": "今回はコースを読み込めなかったため、作業を始めませんでした。しばらくしてからもう一度お試しください。",
        "turn.parent_missing": "サイド会話の親会話が見つかりません。ページを更新して、もう一度お試しください。",
        "turn.failed": "今回の回答は完了しませんでした。もう一度お試しください。",
        "turn.step_failed": "このステップは完了しませんでした。",
        "sandbox.quota": "コードの実行が多すぎます。しばらくしてからもう一度お試しください。",
        "sandbox.unavailable": "コードを実行できませんでした。しばらくしてからもう一度お試しください。",
        "sandbox.command_blocked": "エラー：危険なパターンのためコマンドをブロックしました。",
        "sandbox.disabled_for_account": "このアカウントではコードの実行が無効です。",
        "sandbox.no_backend": "利用可能なサンドボックスバックエンドがありません",
        "skill.empty_tag": (
            "スキルタグは空にできません。小文字、数字、ハイフン、空白、アンダースコアだけを使い、"
            "先頭は英字または数字にしてください。32文字以内です。"
        ),
        "skill.invalid_tag": (
            "スキルタグ「{tag}」は無効です。小文字、数字、ハイフン、空白、アンダースコアだけを使い、"
            "先頭は英字または数字にしてください。32文字以内です。"
        ),
    },
    "en": {
        "library.metadata_read_failed": "The library metadata could not be read. Please try again or contact an administrator.",
        "academic.course_ask": "Create the course “{name}” ({discipline})?",
        "academic.course_elsewhere": "This conversation stays in “{name}”.",
        "academic.course_header": "New course",
        "academic.course_here": "This conversation will belong to it.",
        "academic.course_no": "Not now",
        "academic.course_yes": "Create it",
        "academic.about_me_offer_ask": "Would you like help drafting your About Me?",
        "academic.about_me_offer_header": "Draft About Me",
        "academic.about_me_offer_no": "Not now",
        "academic.about_me_offer_yes": "Yes, help me",
        "academic.about_me_draft_body": "How to address you: {address}\n\nAbout me:\n{free_text}",
        "academic.about_me_no_address": "(not provided)",
        "academic.about_me_no_free_text": "(not provided)",
        "academic.about_me_draft_header": "Save About Me",
        "academic.about_me_not_now": "Don't save",
        "academic.about_me_save": "Save",
        "academic.discipline.math": "mathematics",
        "academic.discipline.cs": "computer science",
        "academic.discipline.engineering": "engineering",
        "academic.discipline.physics": "physics",
        "academic.discipline.chemistry": "chemistry",
        "academic.discipline.medical": "medicine",
        "academic.discipline.other": "other subjects",
        "academic.outline_ask": "The outline of “{name}”, {count} knowledge points in all:",
        "academic.outline_header": "Outline",
        "academic.outline_no": "Not now",
        "academic.outline_yes": "Use this outline",
        "api.content_required": "content is required",
        "api.page_outdated": "This page has been updated. Please refresh.",
        "api.access_busy": "Can't connect right now. Please try again in a moment.",
        "api.conversation_busy": "This conversation is still generating an answer. Please try again when it finishes.",
        "api.conversation_changed": "This conversation was changed on another page. It now shows the latest messages. Please check them before trying again.",
        "api.connection_failed": "The connection failed. Please try again. (Reference: {reference})",
        "api.internal_error": "Something went wrong on the server. Please try again. (Reference: {reference})",
        "api.invalid_channels_config": "Invalid channels config",
        "api.persona_already_exists": "Persona already exists: {name}",
        "api.persona_name_required": "Persona name is required",
        "api.persona_not_found": "Persona not found: {name}",
        "api.soul_already_exists": "Soul '{name}' already exists",
        "api.soul_content_empty": "Custom soul content is empty",
        "api.soul_library_not_found": "Soul '{name}' not found in library",
        "api.soul_not_found": "Soul not found",
        "api.tool_not_found": "Tool '{name}' not found",
        "api.turn_not_started": "The answer could not be started. Please try again in a moment.",
        "api.upload_invalid": "The file did not arrive complete. Please add it again.",
        "api.upload_too_large": "The file is too large. The limit for this format is {limit} MB.",
        "api.upload_quota_exceeded": "You have too many files that are not sent yet (at most {limit} MB or 200 files). Send or remove some, then try again.",
        "api.upload_storage_full": "The server has no room for this file. Please try again later.",
        "api.attachment_unavailable": "These files can no longer be used. Please add them again.",
        "api.attachment_size_exceeded": "The new files of one message can be {limit} MB together.",
        "file.edit_failed": "{path} could not be changed. Please try again. (Reference: {reference})",
        "file.list_failed": "The contents of {path} could not be listed. Please try again. (Reference: {reference})",
        "file.not_found": "{path} was not found. Please check the name or add the file again.",
        "file.outside": "Only files in this conversation's workspace can be used. Please add the file to the conversation and try again.",
        "file.read_failed": "{path} could not be read. Please try again. (Reference: {reference})",
        "file.write_failed": "{path} could not be saved. Please try again. (Reference: {reference})",
        "lesson.empty": "The lesson service returned no answer. Please try again.",
        "lesson.interrupted": "The explanation was interrupted. Please try again.",
        "lesson.not_configured": "The lesson service is not available. Please contact an administrator.",
        "lesson.timeout": "The explanation took too long. Please try again later.",
        "lesson.unreachable": "Unable to reach the lesson service. Please try again later.",
        "mcp.call_failed": "The external tool {server} failed. Please try again. (Reference: {reference})",
        "mcp.connection_lost": "The connection to the external tool {server} was lost. Please try again, or check it in Settings.",
        "mcp.not_connected": "The external tool {server} is not connected. Please check it in Settings.",
        "mcp.call_cancelled": "The call to the external tool {server} was interrupted. Please try again.",
        "mcp.call_disabled": "This function of the external tool {server} is turned off. Please check it in Settings if you need it.",
        "mcp.call_timeout": "The external tool {server} took too long to respond. Please try again later.",
        "mcp.configure_command_or_url": "Server {name!r}: configure either a command (stdio) or a url.",
        "mcp.configure_before_testing": "Configure either a command (stdio) or a url before testing.",
        "mcp.server_error": "Server {name!r}: {error}",
        "mcp.settings_unreadable": "Your MCP settings file could not be read. It was treated as empty.",
        "mcp.server_missing": "No server named {name!r} in your list.",
        "mcp.not_oauth": "This server does not use OAuth; give it a credential instead.",
        "mcp.oauth_callback_incomplete": "The authorization response was incomplete.",
        "mcp.oauth_callback_unknown": "That authorization has expired or already completed. Start it again.",
        "mcp.oauth_done": "Authorized. You can close this tab.",
        "mcp.oauth_failed": "Authorization failed.",
        "mcp.catalog_entry_missing": "No MCP service named {id!r} in the catalog.",
        "mcp.entry_admin_only": (
            "This service runs as a local command and can only be added by an administrator."
        ),
        "mcp.tool_not_available": (
            "This tool is not available in this conversation. "
            "Only the tools listed in the prompt can be called."
        ),
        "model.not_configured": "No usable model has been set up. Please contact an administrator.",
        "model.auth": "The model provider refused access. Please choose another model or contact an administrator.",
        "model.selection_denied": "This model is not available to your account. Please choose another model or contact an administrator.",
        "model.no_model": "You do not have any available models yet. Please contact an administrator.",
        "model.quota": "The model provider's quota is used up. Please choose another model or contact an administrator.",
        "model.rate_limited": "The model provider is limiting requests. Please try again later.",
        "model.timeout": "The response timed out. Please try again later.",
        "model.not_found": "This model is not available. Please choose another model or contact an administrator.",
        "model.too_long": "The content is longer than the model can handle. Please shorten it, or start a new conversation and try again.",
        "model.filtered": "The content did not pass the model provider's review. Please change it and try again.",
        "model.unavailable": "Unable to reach the model provider. Please retry.",
        "model.interrupted": "The model provider interrupted this response. Please retry.",
        "model.other": "The model provider returned an error. Please retry or choose another model. (Reference: {reference})",
        "tool.github_failed": "GitHub could not be read. Please check the repository or number, or try again later.",
        "tool.library_needs_reindex": "This material cannot be searched until its index is rebuilt. Please rebuild it under Knowledge.",
        "tool.library_search_failed": "The material could not be searched. Please try again. (Reference: {reference})",
        "tool.library_failed": "The connected library {library} could not complete this. Please try again. (Reference: {reference})",
        "tool.library_limited": "The library {library} is limiting requests. Please try again later.",
        "tool.library_rejected": "The library {library} refused access. Please check its credentials under Knowledge.",
        "tool.question_bank_failed": "The question bank could not complete this. Please try again. (Reference: {reference})",
        "tool.research_failed": "The paper or code could not be retrieved. Please try again later. (Reference: {reference})",
        "tool.setting_failed": "The setting could not be saved. Please try again. (Reference: {reference})",
        "tool.source_page_failed": "This page or figure of the material could not be opened. Please try again or name another page. (Reference: {reference})",
        "tool.failed": "{tool} failed (Reference: {reference})",
        "tool.timeout": "{tool} timed out",
        "turn.academic_rounds_spent": 'This turn reached its step limit. If something is still open, reply "continue".',
        "turn.academic_time_limit": "This turn reached its time limit and stopped before it was finished. Please try again.",
        "turn.tools_unavailable": "Tools are temporarily unavailable for this turn. Please try again later.",
        "turn.course_unavailable": "The course could not be opened, so nothing was started. Please try again in a moment.",
        "turn.parent_missing": "The parent conversation for this side conversation could not be found. Refresh the page and try again.",
        "turn.failed": "This answer was not completed. Please try again.",
        "turn.step_failed": "This step was not completed.",
        "sandbox.quota": "Code is being run too often. Please try again in a moment.",
        "sandbox.unavailable": "The code could not be run. Please try again later.",
        "sandbox.command_blocked": "Error: command blocked by safety guard (dangerous pattern).",
        "sandbox.disabled_for_account": "Code execution is disabled for your account.",
        "sandbox.no_backend": "no sandbox backend available",
        "skill.empty_tag": (
            "A skill tag cannot be empty. Use lowercase letters, numbers, dashes, spaces, or underscores; "
            "it must start with a letter or number and be at most 32 characters."
        ),
        "skill.invalid_tag": (
            "Invalid skill tag “{tag}”. Use lowercase letters, numbers, dashes, spaces, or underscores; "
            "it must start with a letter or number and be at most 32 characters."
        ),
    },
    "zh": {
        "library.metadata_read_failed": "资料库元数据读不出来。请重试；如果仍然如此，请联系管理员。",
        "academic.course_ask": "要建《{name}》这门课吗？（{discipline}）",
        "academic.course_elsewhere": "这个对话仍然留在《{name}》。",
        "academic.course_header": "建课",
        "academic.course_here": "这个对话会归到这门课。",
        "academic.course_no": "先不建",
        "academic.course_yes": "建这门课",
        "academic.about_me_offer_ask": "要不要我帮你起草“关于我”？",
        "academic.about_me_offer_header": "起草“关于我”",
        "academic.about_me_offer_no": "先不需要",
        "academic.about_me_offer_yes": "好，帮我起草",
        "academic.about_me_draft_body": "称呼：{address}\n\n关于我：\n{free_text}",
        "academic.about_me_no_address": "（未填写）",
        "academic.about_me_no_free_text": "（未填写）",
        "academic.about_me_draft_header": "保存“关于我”",
        "academic.about_me_not_now": "先不保存",
        "academic.about_me_save": "保存",
        "academic.discipline.math": "数学",
        "academic.discipline.cs": "计算机科学",
        "academic.discipline.engineering": "工程",
        "academic.discipline.physics": "物理",
        "academic.discipline.chemistry": "化学",
        "academic.discipline.medical": "医学",
        "academic.discipline.other": "其他学科",
        "academic.outline_ask": "《{name}》的大纲，一共 {count} 个知识点：",
        "academic.outline_header": "大纲",
        "academic.outline_no": "先不用",
        "academic.outline_yes": "用这份大纲",
        "api.content_required": "content 不能为空",
        "api.page_outdated": "页面已更新，请刷新",
        "api.access_busy": "暂时连不上，请稍后再试",
        "api.conversation_busy": "这个对话正在生成回答，请等它完成后再试",
        "api.conversation_changed": "这个对话在别的页面上有了更新，已为你显示最新内容，请看过后再操作",
        "api.connection_failed": "连接失败，请重试。（编号：{reference}）",
        "api.internal_error": "服务器出错了，请重试。（编号：{reference}）",
        "api.invalid_channels_config": "渠道配置无效",
        "api.persona_already_exists": "Persona 已存在：{name}",
        "api.persona_name_required": "Persona 名称不能为空",
        "api.persona_not_found": "未找到 Persona：{name}",
        "api.soul_already_exists": "Soul '{name}' 已存在",
        "api.soul_content_empty": "自定义 soul 内容为空",
        "api.soul_library_not_found": "素材库中未找到 soul '{name}'",
        "api.soul_not_found": "未找到 soul",
        "api.tool_not_found": "未找到工具 '{name}'",
        "api.turn_not_started": "这次没能开始回答，请稍后再试一次。",
        "api.upload_invalid": "文件没有完整收到，请重新添加。",
        "api.upload_too_large": "文件太大，这种格式最大 {limit} MB。",
        "api.upload_quota_exceeded": "还没发送的文件太多了（最多 {limit} MB 或 200 个），请先发送或移除一些再试。",
        "api.upload_storage_full": "服务器空间不足，暂时收不下这个文件，请稍后再试。",
        "api.attachment_unavailable": "有文件已经不能用了，请重新添加。",
        "api.attachment_size_exceeded": "一条消息里新添加的文件合计最多 {limit} MB。",
        "file.edit_failed": "没能修改 {path}，请重试。（编号：{reference}）",
        "file.list_failed": "没能列出 {path} 里的内容，请重试。（编号：{reference}）",
        "file.not_found": "没有找到 {path}，请确认名称，或重新添加这个文件。",
        "file.outside": "只能使用这次对话工作区里的文件，请先把文件添加到对话再试。",
        "file.read_failed": "没能读取 {path}，请重试。（编号：{reference}）",
        "file.write_failed": "没能保存 {path}，请重试。（编号：{reference}）",
        "lesson.empty": "讲解服务没有返回内容，请重试。",
        "lesson.interrupted": "讲解中断了，请重试。",
        "lesson.not_configured": "讲解服务暂时不能用，请联系管理员。",
        "lesson.timeout": "讲解等待超时，请稍后重试。",
        "lesson.unreachable": "无法连接讲解服务，请稍后重试。",
        "mcp.call_failed": "外部工具 {server} 运行失败，请重试。（编号：{reference}）",
        "mcp.connection_lost": "和外部工具 {server} 的连接断开了，请重试，或到设置里检查连接。",
        "mcp.not_connected": "外部工具 {server} 没有连接，请到设置里检查。",
        "mcp.call_cancelled": "外部工具 {server} 的运行被中断，请重试。",
        "mcp.call_disabled": "外部工具 {server} 的这项功能已关闭，需要时请到设置里检查。",
        "mcp.call_timeout": "外部工具 {server} 响应超时，请稍后重试。",
        "mcp.configure_command_or_url": "服务器 {name!r}：请配置 command（stdio）或 url。",
        "mcp.configure_before_testing": "测试前请先配置 command（stdio）或 url。",
        "mcp.server_error": "服务器 {name!r}：{error}",
        "mcp.settings_unreadable": "MCP 设置文件读不了，已按空设置处理。",
        "mcp.server_missing": "你的列表中没有名为 {name!r} 的服务器。",
        "mcp.not_oauth": "该服务器不使用 OAuth，请改为填写凭据。",
        "mcp.oauth_callback_incomplete": "授权回调信息不完整。",
        "mcp.oauth_callback_unknown": "该授权已过期或已完成，请重新发起。",
        "mcp.oauth_done": "已授权，可以关闭此页。",
        "mcp.oauth_failed": "授权失败。",
        "mcp.catalog_entry_missing": "目录中没有名为 {id!r} 的 MCP 服务。",
        "mcp.entry_admin_only": "该服务以本地命令方式运行，只能由管理员添加。",
        "mcp.tool_not_available": "该工具在本次对话中不可用，只能调用提示中列出的工具。",
        "model.not_configured": "还没有配置好可用的模型，请联系管理员。",
        "model.auth": "模型服务拒绝了访问，请换一个模型，或联系管理员。",
        "model.selection_denied": "这个模型没有授权给你，请换一个模型，或联系管理员。",
        "model.no_model": "你还没有可用的模型，请联系管理员。",
        "model.quota": "模型服务的额度已用完，请换一个模型，或联系管理员。",
        "model.rate_limited": "模型服务正在限制请求频率，请稍后重试。",
        "model.timeout": "响应超时，请稍后重试。",
        "model.not_found": "当前模型不可用，请换一个模型，或联系管理员。",
        "model.too_long": "内容超出了模型能处理的长度，请缩短内容，或新建对话后重试。",
        "model.filtered": "内容未通过模型服务的审核，请修改后再试。",
        "model.unavailable": "无法连接模型服务，请重试。",
        "model.interrupted": "模型服务中断了本次回答，请重试。",
        "model.other": "模型服务返回了错误，请重试，或换一个模型。（编号：{reference}）",
        "tool.github_failed": "没能从 GitHub 读到内容，请核对仓库名或编号，或稍后重试。",
        "tool.library_needs_reindex": "这份资料要重新建立索引才能检索，请到知识库里重建索引。",
        "tool.library_search_failed": "没能检索这份资料，请重试。（编号：{reference}）",
        "tool.library_failed": "已连接的资料库 {library} 没能完成这次操作，请重试。（编号：{reference}）",
        "tool.library_limited": "资料库 {library} 正在限制请求频率，请稍后重试。",
        "tool.library_rejected": "资料库 {library} 拒绝了访问，请到知识库里检查它的凭据。",
        "tool.question_bank_failed": "题库没能完成这次操作，请重试。（编号：{reference}）",
        "tool.research_failed": "没能取到论文或代码资料，请稍后重试。（编号：{reference}）",
        "tool.setting_failed": "设置没能保存，请重试。（编号：{reference}）",
        "tool.source_page_failed": "没能打开资料里的这一页或这张图，请重试，或换一页。（编号：{reference}）",
        "tool.failed": "{tool} 运行失败（编号：{reference}）",
        "tool.timeout": "{tool} 运行超时",
        "turn.academic_rounds_spent": "这一轮能用的步数已经用完。如果还有没办完的，回复“继续”就行。",
        "turn.academic_time_limit": "这一轮用时到了上限，没有办完就停了，请重试。",
        "turn.tools_unavailable": "本次暂时无法使用工具，请稍后重试。",
        "turn.course_unavailable": "这次没能读到课程，所以没有开始，请稍后再试一次。",
        "turn.parent_missing": "找不到旁支对话的父对话，请刷新后重试。",
        "turn.failed": "这次回答没有完成，请重试。",
        "turn.step_failed": "这一步没有完成。",
        "sandbox.quota": "代码运行得太频繁，请稍后再试。",
        "sandbox.unavailable": "代码没能运行，请稍后重试。",
        "sandbox.command_blocked": "错误：命令被安全防护拦截（匹配危险模式）。",
        "sandbox.disabled_for_account": "你的账号已禁用代码执行。",
        "sandbox.no_backend": "没有可用的沙箱后端",
        "skill.empty_tag": "技能标签不能为空。请填写小写字母、数字、短横线、空格或下划线，且开头必须是字母或数字，最长 32 个字符。",
        "skill.invalid_tag": (
            "技能标签“{tag}”不合规。请使用小写字母、数字、短横线、空格或下划线，且开头必须是字母或数字，最长 32 个字符。"
        ),
    },
}


#: The language of the conversation being answered; it can differ from the interface's.
_TURN_LANGUAGE: ContextVar[str | None] = ContextVar("turn_language", default=None)


@contextmanager
def turn_language(language: str | None) -> Iterator[None]:
    """Write the notices of this task in ``language``; None keeps the current choice."""
    if not language:
        yield
        return
    token = _TURN_LANGUAGE.set(language)
    try:
        yield
    finally:
        _TURN_LANGUAGE.reset(token)


def current_language(default: str = "en") -> str:
    """The conversation's language while one is being answered, else the interface's."""
    if language := _TURN_LANGUAGE.get():
        return _parse_language(language)
    try:
        from deeptutor.services.settings.interface_settings import get_ui_language

        return _parse_language(get_ui_language(default=default))
    except Exception:
        return _parse_language(default)


def t(key: str, default: str = "", *, language: str | None = None, **kwargs: Any) -> str:
    lang = _parse_language(language) if language else current_language()
    text = _MESSAGES.get(lang, {}).get(key) or _MESSAGES["en"].get(key) or default
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return text
    return text


def messages() -> Iterator[tuple[str, str]]:
    """Every key with its text, once for each language."""
    for texts in _MESSAGES.values():
        yield from texts.items()


__all__ = ["current_language", "messages", "t", "turn_language"]
