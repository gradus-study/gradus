# Modified by the Gradus project, 2026.
"""The quiz-judge WebSocket: who may use it, what the model is asked, what the learner gets.

Every request goes through the real sign-in, settings, model grants and attachment storage. Two
things are scripted. The model answers from memory: mostly as the provider's server, and as
``quiz_judge.llm_stream`` where a test needs exact chunks or a failure between them. The network
end of the socket is a ``Visit``, because only that end can break at a chosen frame.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from unittest.mock import MagicMock

from fastapi import WebSocketDisconnect
import pytest

from deeptutor.access.account import account_context
from deeptutor.api.routers import quiz_judge
from deeptutor.api.routers.quiz_judge import (
    SUPPORTED_JUDGE_LANGUAGES,
    build_judge_user_prompt,
)
from deeptutor.services.auth import issue_session
from deeptutor.services.settings.interface_settings import update_ui_settings
from deeptutor.services.storage.attachment_store import (
    get_attachment_store,
    reset_attachment_store,
)
from tests._support.judge_visit import Visit
from tests._support.model_server import ModelServer, prompt_text, serve_models
from tests.casdoor_fake import load_grant, save_grant

#: The account whose context surrounds every test, see ``api_account_context``.
CALLER = "test-admin"

# Models come from the catalog that the ``judge_model`` fixture publishes.
pytestmark = pytest.mark.real_llm_resolver


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _judge_payload(**overrides) -> dict:
    payload = {
        "question": "What is 2+2?",
        "question_type": "short_answer",
        "options": None,
        "correct_answer": "4",
        "explanation": "2+2 equals 4.",
        "user_answer": "4",
        "language": "en",
    }
    payload.update(overrides)
    return payload


class _ScriptedStream:
    """Drop-in replacement for ``quiz_judge.llm_stream``.

    Records every call and replays scripted chunks. ``endless=True`` keeps
    yielding (with a consumed counter) so a disconnect test can prove the
    handler stopped pulling from the stream. ``exc`` is raised after the
    chunks are exhausted.
    """

    def __init__(self, chunks=(), *, exc: Exception | None = None, endless: bool = False):
        self.chunks = list(chunks)
        self.exc = exc
        self.endless = endless
        self.calls: list[dict] = []
        self.consumed = 0

    async def __call__(self, *, prompt: str, system_prompt: str, **kwargs):
        self.calls.append({"prompt": prompt, "system_prompt": system_prompt, **kwargs})
        if self.endless:
            while True:
                self.consumed += 1
                yield "chunk"
        for chunk in self.chunks:
            self.consumed += 1
            yield chunk
        if self.exc is not None:
            raise self.exc


def _visit(request: dict | str | None, account: str = "alice", **failures) -> Visit:
    """A whole connection of a signed-in account."""
    return asyncio.run(Visit(request, issue_session(account), **failures).run())


def _answer(text: str) -> list[dict]:
    """The frames of an undisturbed judgment of one chunk."""
    return [{"type": "started"}, {"type": "text", "content": text}, {"type": "done"}]


def _script(monkeypatch, *args, **kwargs) -> _ScriptedStream:
    stream = _ScriptedStream(*args, **kwargs)
    monkeypatch.setattr(quiz_judge, "llm_stream", stream)
    return stream


def _save_image(account: str, data: bytes, *, session_id="s 1", filename="photo.jpg") -> str:
    """Put a picture into a conversation of an account, and return its address."""
    with account_context(account):
        from deeptutor.services.session.sqlite_store import get_sqlite_session_store

        store = get_sqlite_session_store()
        if asyncio.run(store.get_session(session_id)) is None:
            asyncio.run(store.create_session(session_id=session_id))
        put = get_attachment_store().put(
            session_id=session_id, attachment_id="att 2", filename=filename, data=data
        )
        return asyncio.run(put)


def _image_urls(model: ModelServer) -> list[str]:
    """The pictures of the only request, which comes with one text before them."""
    [request] = model.requests
    content = request["messages"][1]["content"]
    assert [part["type"] for part in content] == ["text"] + ["image_url"] * (len(content) - 1)
    return [part["image_url"]["url"] for part in content[1:]]


@pytest.fixture
def judge_model(make_user, casdoor_models, monkeypatch):
    """The provider's server, for two learners who were each given one model.

    What the site registered about a model contradicts what its name suggests: Alice's sees
    pictures, Bob's does not.
    """
    from deeptutor.services.llm.config import clear_llm_config_cache

    models = [
        {"id": "seeing", "model": "gpt-3.5-turbo", "capabilities": {"vision": True}},
        {"id": "blind", "model": "gpt-4o-mini", "capabilities": {"vision": False}},
    ]
    profile = {
        "id": "site",
        "name": "Site",
        "binding": "custom",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-test",
        "models": [{"name": model["id"], **model} for model in models],
    }
    llm = {"active_profile_id": "site", "active_model_id": "seeing", "profiles": [profile]}
    casdoor_models({"version": 1, "services": {"llm": llm}})
    for account, model_id in {"alice": "seeing", "bob": "blind"}.items():
        make_user(account)
        grant = load_grant(account)
        grant["models"]["llm"] = [{"profile_id": "site", "model_ids": [model_id]}]
        save_grant(account, grant)
    chat, model = serve_models(monkeypatch)
    model.answer = "ok"
    clear_llm_config_cache()
    reset_attachment_store()
    yield model
    clear_llm_config_cache()
    reset_attachment_store()
    # The router hides a failed request from the learner, so it is looked for here.
    assert chat.requests == [] and chat.unserved + model.unserved == []


@pytest.fixture
def raising_reset(monkeypatch) -> MagicMock:
    """Make the last step of a connection fail, which no input can bring about."""
    from deeptutor.access import account

    spy = MagicMock(side_effect=RuntimeError("reset boom"))
    monkeypatch.setattr(account, "reset_current_user", spy)
    return spy


# ---------------------------------------------------------------------------
# Prompt assembly (pure functions)
# ---------------------------------------------------------------------------


class TestBuildJudgeUserPrompt:
    def test_zh_prompt_carries_question_options_answer_explanation_and_image_note(self):
        prompt = build_judge_user_prompt(
            language="zh",
            question="地球绕太阳一圈需要多久？",
            question_type="single_choice",
            options={"A": "一天", "B": "一年", "C": "一个月"},
            correct_answer="B",
            explanation="地球公转周期约365天。",
            user_answer="B",
            has_image=True,
            image_count=1,
        )
        assert "题目类型：single_choice" in prompt
        assert "题干：\n地球绕太阳一圈需要多久？" in prompt
        assert "选项：" in prompt
        assert "  A. 一天" in prompt
        assert "  B. 一年" in prompt
        assert "参考答案：\nB" in prompt
        assert "参考解析：\n地球公转周期约365天。" in prompt
        assert "学习者作答：\nB" in prompt
        assert "一张图片" in prompt
        assert prompt.endswith("请针对该学习者的具体作答给出 AI 评判。")

    def test_zh_prompt_reports_multi_image_count(self):
        prompt = build_judge_user_prompt(
            language="zh",
            question="证明勾股定理",
            question_type="proof",
            options=None,
            correct_answer="见参考",
            explanation="多种证法均可",
            user_answer="如图所示",
            has_image=True,
            image_count=3,
        )
        assert "另附了 3 张图片" in prompt

    def test_zh_prompt_without_optional_fields_omits_them(self):
        prompt = build_judge_user_prompt(
            language="zh",
            question="1+1=?",
            question_type="",
            options=None,
            correct_answer="",
            explanation="",
            user_answer="2",
            has_image=False,
            image_count=0,
        )
        assert "题目类型：unknown" in prompt
        assert "选项" not in prompt
        assert "参考答案" not in prompt
        assert "参考解析" not in prompt
        assert "图片" not in prompt

    def test_image_only_answer_gets_zh_placeholder(self):
        prompt = build_judge_user_prompt(
            language="zh",
            question="画出示意图",
            question_type="drawing",
            options=None,
            correct_answer="任意合理示意",
            explanation="",
            user_answer="   ",
            has_image=True,
            image_count=1,
        )
        assert "（仅提交了图片，无文字作答）" in prompt

    def test_en_prompt_carries_question_answer_and_unknown_type(self):
        prompt = build_judge_user_prompt(
            language="en",
            question="What is 2+2?",
            question_type="",
            options=None,
            correct_answer="4",
            explanation="2+2 equals 4.",
            user_answer="4",
            has_image=False,
            image_count=0,
        )
        assert "Question type: unknown" in prompt
        assert "Question:\nWhat is 2+2?" in prompt
        assert "Reference answer:\n4" in prompt
        assert "Reference explanation:\n2+2 equals 4." in prompt
        assert "Learner's answer:\n4" in prompt
        assert "attached" not in prompt

    def test_en_prompt_renders_options_and_multi_image_note(self):
        prompt = build_judge_user_prompt(
            language="en",
            question="Pick the primes",
            question_type="multi_choice",
            options={"A": "2", "B": "4", "C": "5"},
            correct_answer="A and C",
            explanation="2 and 5 are prime.",
            user_answer="A",
            has_image=True,
            image_count=2,
        )
        assert "Options:" in prompt
        assert "  A. 2" in prompt
        assert "  B. 4" in prompt
        assert "The learner attached 2 images" in prompt

    def test_image_only_answer_gets_en_placeholder(self):
        prompt = build_judge_user_prompt(
            language="en",
            question="Sketch the graph",
            question_type="drawing",
            options=None,
            correct_answer="any correct sketch",
            explanation="",
            user_answer="",
            has_image=True,
            image_count=1,
        )
        assert "(only an image was submitted, no typed answer)" in prompt
        assert "attached an image as part of the answer" in prompt

    def test_unrenderable_options_are_dropped_not_fatal(self):
        class _BadOptions(dict):
            def items(self):
                raise TypeError("unrenderable")

        prompt = build_judge_user_prompt(
            language="en",
            question="Q",
            question_type="t",
            options=_BadOptions(A="a"),
            correct_answer="a",
            explanation="",
            user_answer="a",
            has_image=False,
            image_count=0,
        )
        assert "Options:" not in prompt
        assert "Question:\nQ" in prompt


# ---------------------------------------------------------------------------
# Who may use the judge
# ---------------------------------------------------------------------------


def _signed_out() -> str:
    from deeptutor.multi_user.application_sessions import revoke_session

    token = issue_session("alice")
    revoke_session(token)
    return token


def _disabled() -> str:
    from deeptutor.multi_user.identity import set_disabled

    token = issue_session("alice")
    set_disabled("alice", True, sync_provider=False)
    return token


def _forged() -> str:
    from jose import jwt

    claims = jwt.get_unverified_claims(issue_session("alice"))
    return jwt.encode(claims, "not the key of this site", algorithm="HS256")


@pytest.mark.usefixtures("judge_model")
class TestJudgeSignIn:
    @pytest.mark.parametrize(
        "token",
        [
            pytest.param(lambda: None, id="none"),
            pytest.param(lambda: "not-a-token", id="garbage"),
            pytest.param(_forged, id="forged"),
            pytest.param(_signed_out, id="signed-out"),
            pytest.param(_disabled, id="disabled-account"),
        ],
    )
    def test_a_visitor_without_a_valid_session_gets_no_judgment(self, judge_model, token):
        visit = asyncio.run(Visit(_judge_payload(), token()).run())

        assert visit.accepted is False
        assert visit.frames == []
        # The refusal of the sign-in check itself; the judge adds nothing to it.
        assert visit.closed == 4001
        assert visit.account_afterwards == CALLER
        assert judge_model.requests == []

    def test_the_next_account_gets_nothing_of_the_one_before(self, judge_model):
        for_alice = _save_image("alice", b"alice's page")
        with account_context("alice"):
            update_ui_settings({"response_language": "zh"})
        request = _judge_payload(
            user_answer="see my page", user_answer_images=[{"url": for_alice}], language=""
        )

        async def both() -> list[Visit]:
            # In one task, where an account that was not taken back would still be in effect.
            return [
                await Visit(request, issue_session(account)).run() for account in ("alice", "bob")
            ]

        alice, bob = asyncio.run(both())

        assert alice.frames == _answer("ok")
        assert bob.frames == [
            {"type": "started"},
            {
                "type": "text",
                "content": "Could not read these images: photo.jpg. Judging will continue from the remaining answer.",
            },
            {"type": "text", "content": "ok"},
            {"type": "done"},
        ]
        assert alice.account_afterwards == bob.account_afterwards == CALLER
        of_alice, of_bob = judge_model.requests
        encoded = base64.b64encode(b"alice's page").decode("ascii")
        assert of_alice["model"] == "gpt-3.5-turbo"
        assert encoded in json.dumps(of_alice)
        assert "全程使用中文。" in prompt_text(of_alice)
        assert of_bob["model"] == "gpt-4o-mini"
        assert encoded not in json.dumps(of_bob)
        assert "Reply in English." in prompt_text(of_bob)


# ---------------------------------------------------------------------------
# WebSocket protocol
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("judge_model")
class TestJudgeVerdicts:
    """The three judgment outcomes a learner can receive, end to end."""

    @pytest.mark.parametrize(
        "scenario,answer,verdict_chunks",
        [
            (
                "correct",
                "4",
                ["✅ Correct — 4 is right.", " 2+2 equals 4, well done."],
            ),
            (
                "wrong",
                "5",
                ["❌ Incorrect — 5 is not 2+2.", " The sum is 4."],
            ),
            (
                "multi_answer",
                "A",
                ["⚠️ Partially correct — A is prime but C also is.", " Both A and C were valid."],
            ),
        ],
    )
    def test_verdict_chunks_are_streamed_then_done(
        self, monkeypatch, scenario, answer, verdict_chunks
    ):
        stream = _script(monkeypatch, verdict_chunks)
        payload = _judge_payload(user_answer=answer)
        if scenario == "multi_answer":
            payload.update(
                question="Pick the primes",
                question_type="multi_choice",
                options={"A": "2", "B": "4", "C": "5"},
                correct_answer="A and C",
                explanation="2 and 5 are prime.",
            )

        visit = _visit(payload)

        assert visit.frames == [
            {"type": "started"},
            {"type": "text", "content": verdict_chunks[0]},
            {"type": "text", "content": verdict_chunks[1]},
            {"type": "done"},
        ]
        assert visit.closed == 1000
        assert len(stream.calls) == 1
        call = stream.calls[0]
        assert "reference answer, and explanation" in call["system_prompt"]
        assert "key reason" in call["system_prompt"]
        assert "Reply in English." in call["system_prompt"]
        assert call["prompt"].startswith("Question type:")
        assert "Learner's answer:\n" + answer in call["prompt"]
        if scenario == "multi_answer":
            assert "Options:" in call["prompt"]
            assert "Reference answer:\nA and C" in call["prompt"]
        assert visit.account_afterwards == CALLER

    def test_the_provider_is_asked_with_both_prompts_and_its_words_are_relayed(self, judge_model):
        judge_model.answer = "✅ Correct — 4 is right."

        assert _visit(_judge_payload()).frames == _answer("✅ Correct — 4 is right.")

        [request] = judge_model.requests
        system, user = request["messages"]
        assert system["role"] == "system" and "Reply in English." in system["content"]
        assert user["role"] == "user" and "Learner's answer:\n4" in user["content"]

    def test_empty_llm_chunks_are_not_relayed(self, monkeypatch):
        _script(monkeypatch, ["", "real text", ""])
        assert _visit(_judge_payload()).frames == _answer("real text")


class TestJudgeRequestValidation:
    @pytest.mark.parametrize(
        ("request_sent", "message"),
        [
            pytest.param(_judge_payload(question="   "), "Question is required", id="no-question"),
            pytest.param("{not json", "Invalid request", id="invalid-json"),
            pytest.param(
                _judge_payload(user_answer="   "),
                "No answer to judge — submit a typed answer or attach an image.",
                id="no-answer",
            ),
        ],
    )
    def test_an_unusable_request_is_refused_without_llm_call(
        self, judge_model, request_sent, message
    ):
        visit = _visit(request_sent)
        assert visit.frames == [{"type": "error", "content": message}]
        assert visit.closed == 1000
        assert judge_model.requests == []
        assert visit.account_afterwards == CALLER


class TestJudgeLanguage:
    @pytest.mark.parametrize(
        ("requested", "saved", "phrases"),
        [
            pytest.param(
                "ja",
                "zh",
                ["主な根拠を示してください", "日本語で回答してください。"],
                id="requested",
            ),
            pytest.param("klingon", "zh", ["哪里做对了", "全程使用中文。"], id="account-setting"),
            # French is a language of the settings that the judge has no prompt for.
            pytest.param("", "fr", ["key reason", "Reply in English."], id="neither"),
        ],
    )
    def test_the_judge_speaks_the_requested_language_or_that_of_the_account(
        self, judge_model, requested, saved, phrases
    ):
        with account_context("alice"):
            update_ui_settings({"response_language": saved})
        judge_model.answer = "正解"

        assert _visit(_judge_payload(language=requested)).frames == _answer("正解")

        [request] = judge_model.requests
        for phrase in phrases:
            assert phrase in request["messages"][0]["content"]

    def test_supported_languages_mirror_available_prompts(self):
        assert SUPPORTED_JUDGE_LANGUAGES == {"zh", "en", "ja"}


class TestJudgeImages:
    @pytest.mark.parametrize(
        ("language", "notice"),
        [
            ("zh", "以下图片无法读取：diagram.png"),
            ("en", "Could not read these images: diagram.png"),
            ("ja", "次の画像を読み込めませんでした：diagram.png"),
        ],
    )
    def test_missing_image_notice_is_sent_to_the_learner_in_the_selected_language(
        self, judge_model, language, notice
    ):
        visit = _visit(
            _judge_payload(
                user_answer_images=[
                    {"url": "/files/attachments/missing-session/a1/diagram.png"}
                ],
                language=language,
            )
        )

        assert visit.frames == [
            {"type": "started"},
            {"type": "text", "content": notice + {
                "zh": "。仍将根据其余作答继续判题。",
                "en": ". Judging will continue from the remaining answer.",
                "ja": "。ほかの解答内容に基づいて採点を続けます。",
            }[language]},
            {"type": "text", "content": "ok"},
            {"type": "done"},
        ]
        content = judge_model.requests[0]["messages"][1]["content"]
        assert "/files/attachments/" not in json.dumps(content)

    @pytest.mark.parametrize(
        ("filename", "mime"),
        [
            (None, "image/png"),
            ("", "image/png"),
            ("photo.png", "image/png"),
            ("photo.PNG", "image/png"),
            ("photo.jpg", "image/jpeg"),
            ("photo.JPEG", "image/jpeg"),
            ("anim.gif", "image/gif"),
            ("pic.webp", "image/webp"),
            ("noext", "image/png"),
            ("weird.tiff", "image/png"),
            ("a.b.jpg", "image/jpeg"),
        ],
    )
    def test_ws_request_preserves_supported_image_mime_rules(self, judge_model, filename, mime):
        image = {"base64": "QUJD"}
        if filename is not None:
            image["filename"] = filename

        assert _visit(_judge_payload(user_answer_images=[image])).frames == _answer("ok")

        assert _image_urls(judge_model) == [f"data:{mime};base64,QUJD"]

    def test_ws_payloads_build_multimodal_content_and_retain_url_fallbacks(
        self, judge_model, monkeypatch
    ):
        saved = _save_image("alice", b"\xff\xd8jpeg-bytes")
        broken = _save_image("alice", b"unreadable", filename="broken.jpg")
        assert saved.startswith("/files/attachments/s%201/att%202/photo.jpg")
        read_bytes = Path.read_bytes

        def failing_disk(path: Path) -> bytes:
            if path.name.endswith("broken.jpg"):
                raise OSError("disk read failed")
            return read_bytes(path)

        # A failing disk; file permissions would not stop a test run by root.
        monkeypatch.setattr(Path, "read_bytes", failing_disk)
        records = [
            # The type that the page states counts, not the one that the name suggests.
            {"base64": "QUJD", "filename": "direct.png", "mime_type": "image/jpeg"},
            {"url": saved, "filename": "photo.jpg"},
            # Conversations saved before the address changed still carry the old one.
            {"url": saved.replace("/files/", "/api/"), "filename": "photo.jpg"},
            {"url": "/api/attachments/s/a/missing.png", "filename": "missing.png"},
            {"url": broken, "filename": "broken.jpg"},
            {"filename": "empty.png"},
            {"base64": "REVG", "filename": "last.webp"},
        ]

        visit = _visit(
            _judge_payload(
                user_answer="typed first",
                user_answer_images=records,
                language="zh",
            )
        )

        assert visit.frames == [
            {"type": "started"},
            {
                "type": "text",
                "content": "以下图片无法读取：missing.png、broken.jpg。仍将根据其余作答继续判题。",
            },
            {"type": "text", "content": "ok"},
            {"type": "done"},
        ]
        assert "typed first" in judge_model.prompt
        local = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8jpeg-bytes").decode("ascii")
        assert _image_urls(judge_model) == [
            "data:image/jpeg;base64,QUJD",
            local,
            local,
            "data:image/webp;base64,REVG",
        ]
        assert "missing.png" in judge_model.prompt
        assert "broken.jpg" in judge_model.prompt
        assert "以下图片无法获取" in judge_model.prompt
        content = judge_model.requests[0]["messages"][1]["content"]
        assert all(
            not (
                part.get("type") == "image_url"
                and part["image_url"]["url"].startswith(
                    ("/files/attachments/", "/api/attachments/")
                )
            )
            for part in content
        )
        assert any(
            frame["type"] == "text" and "missing.png" in frame.get("content", "")
            for frame in visit.frames
        )

    def test_image_from_deleted_conversation_is_not_sent_to_the_judge(self, judge_model):
        from deeptutor.services.session.sqlite_store import get_sqlite_session_store

        with account_context("alice"):
            store = get_sqlite_session_store()
            session = asyncio.run(store.create_session(session_id="deleted-quiz"))
        image = _save_image("alice", b"deleted conversation image", session_id=session["id"])
        with account_context("alice"):
            assert asyncio.run(store.delete_session(session["id"])) is True

        visit = _visit(_judge_payload(user_answer_images=[{"url": image}]))

        assert visit.frames == [
            {"type": "started"},
            {
                "type": "text",
                "content": "Could not read these images: photo.jpg. Judging will continue from the remaining answer.",
            },
            {"type": "text", "content": "ok"},
            {"type": "done"},
        ]
        [request] = judge_model.requests
        assert "deleted conversation image" not in json.dumps(request)
        assert image not in json.dumps(request)
        assert "photo.jpg" in judge_model.prompt

    def test_only_the_named_picture_of_the_own_account_is_read(self, judge_model):
        own = _save_image("alice", b"her page")
        other_account = _save_image("bob", b"his page", session_id="bob's chat")
        addresses = [
            other_account,
            # Her picture named through another conversation, directly and by climbing out of it.
            own.replace("s%201", "s%202"),
            own.replace("s%201/att%202", "s%202/..%2Fs%201%2Fatt%202"),
        ]
        read_contents: list[bytes] = []
        read_bytes = Path.read_bytes

        def record_read(path: Path) -> bytes:
            content = read_bytes(path)
            read_contents.append(content)
            return content
        images = [{"url": url} for url in addresses]

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Path, "read_bytes", record_read)
            visit = _visit(_judge_payload(user_answer_images=images))

        assert visit.frames[0] == {"type": "started"}
        assert visit.frames[1]["type"] == "text"
        assert visit.frames[1]["content"].count("photo.jpg") == 3
        assert visit.frames[2:] == [{"type": "text", "content": "ok"}, {"type": "done"}]
        assert "her page" not in json.dumps(judge_model.requests)
        assert "his page" not in json.dumps(judge_model.requests)
        assert b"his page" not in read_contents
        assert any("photo.jpg" in frame.get("content", "") for frame in visit.frames)

    def test_vision_model_receives_multimodal_messages_with_image_mimes(self, judge_model):
        judge_model.answer = "looking at your sketch"
        payload = _judge_payload(
            user_answer="",
            user_answer_images=[
                {"base64": "data:image/jpeg;base64,QUJD", "filename": "work.jpg"},
                {
                    "url": "https://cdn.example.com/sketch.webp",
                    "filename": "sketch.webp",
                    "mime_type": "image/webp",
                },
                "not-a-dict",  # junk entries are skipped
                {"filename": "no-payload.png"},  # neither base64 nor url → skipped
            ],
        )

        visit = _visit(payload)

        assert visit.frames == _answer("looking at your sketch")
        system, user = judge_model.requests[0]["messages"]
        assert system["role"] == "system"
        assert "key reason" in system["content"]
        assert "Reply in English." in system["content"]
        assert user["content"][0]["type"] == "text"
        text = user["content"][0]["text"]
        assert "(only an image was submitted, no typed answer)" in text
        assert "The learner attached 2 images" in text
        # data: prefix stripped, mime preserved from the record / guessed from filename
        assert _image_urls(judge_model) == [
            "data:image/jpeg;base64,QUJD",
            "https://cdn.example.com/sketch.webp",
        ]
        assert visit.account_afterwards == CALLER

    def test_non_vision_model_judges_the_typed_answer_text_only(self, judge_model):
        judge_model.answer = "text-only feedback"
        image = {"base64": "QUJD", "filename": "work.jpg", "mime_type": "image/jpeg"}
        payload = _judge_payload(user_answer="my written reasoning", user_answer_images=[image])

        visit = _visit(payload, account="bob")

        assert visit.frames == _answer("text-only feedback")
        [request] = judge_model.requests
        assert request["model"] == "gpt-4o-mini"
        content = request["messages"][1]["content"]
        assert isinstance(content, str)
        assert "my written reasoning" in content
        assert "attached an image" in content
        assert "QUJD" not in json.dumps(request)
        assert visit.account_afterwards == CALLER

    def test_legacy_single_image_form_is_normalized(self, judge_model):
        payload = _judge_payload(
            user_answer_image="data:image/png;base64,QUJD", image_filename="scan.png"
        )

        assert _visit(payload).frames == _answer("ok")

        assert _image_urls(judge_model) == ["data:image/png;base64,QUJD"]
        assert "attached an image" in judge_model.prompt

    def test_the_filename_of_a_legacy_image_decides_its_type(self, judge_model):
        payload = _judge_payload(user_answer_image="QUJD", image_filename="scan.webp")
        assert _visit(payload).frames == _answer("ok")
        assert _image_urls(judge_model) == ["data:image/webp;base64,QUJD"]

    @pytest.mark.parametrize(
        "images",
        [
            # "data:" with no comma — the payload split fails, the entry is dropped
            pytest.param(
                {
                    "user_answer_images": [
                        {"base64": "data:image/png;base64-no-comma", "filename": "x.png"}
                    ]
                },
                id="no-comma",
            ),
            # "data:...," splits to an empty payload — falsy, treated as no image
            pytest.param({"user_answer_image": "data:image/png;base64,"}, id="legacy-empty"),
            pytest.param(
                {"user_answer_image": "data:image/png;base64-no-comma"}, id="legacy-no-comma"
            ),
        ],
    )
    def test_malformed_data_urls_are_dropped(self, judge_model, images):
        judge_model.answer = "fine"

        visit = _visit(_judge_payload(user_answer="written answer", **images))

        assert visit.frames == _answer("fine")
        content = judge_model.requests[0]["messages"][1]["content"]
        assert isinstance(content, str) and "written answer" in content
        assert "attached an image" not in content


# ---------------------------------------------------------------------------
# Failure & cleanup paths
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("judge_model")
class TestJudgeDisconnectAndCleanup:
    @pytest.mark.parametrize(
        ("failure", "closed"),
        [
            # The two ways a server reports that the page has left. A lost connection is known to
            # be gone; after the other one the judge still closes its side.
            pytest.param(OSError("connection lost"), None, id="lost"),
            pytest.param(RuntimeError("socket already closing"), 1000, id="closing"),
        ],
    )
    def test_client_disconnect_mid_stream_stops_pulling_and_cleans_up(
        self, monkeypatch, failure, closed
    ):
        stream = _script(monkeypatch, endless=True)

        visit = _visit(_judge_payload(), breaks_at=4, breaks_with=failure)

        # started + 2 text frames delivered; the 3rd chunk's send fails → break
        assert [frame["type"] for frame in visit.frames] == ["started", "text", "text"]
        assert stream.consumed == 3
        assert visit.accepted is True
        assert visit.closed == closed
        assert visit.account_afterwards == CALLER

    def test_client_disconnect_hangs_up_on_the_provider(self, judge_model):
        judge_model.may_finish.clear()

        visit = _visit(_judge_payload(), breaks_at=2, breaks_with=OSError("connection lost"))

        assert visit.frames == [{"type": "started"}]
        assert judge_model.hung_up is True

    @pytest.mark.parametrize(
        ("chunks", "failure", "message"),
        [
            (["partial"], TimeoutError(), "AI judge timed out. Please try again."),
            ([], RuntimeError("judge backend exploded"), "AI judge failed. Please try again."),
        ],
        ids=["timeout", "failure"],
    )
    def test_a_broken_stream_is_reported_and_the_socket_closed(
        self, monkeypatch, chunks, failure, message
    ):
        _script(monkeypatch, chunks, exc=failure)

        visit = _visit(_judge_payload())

        assert visit.frames == [
            {"type": "started"},
            *({"type": "text", "content": chunk} for chunk in chunks),
            {"type": "error", "content": message},
        ]
        assert visit.closed == 1000
        assert visit.account_afterwards == CALLER

    def test_stream_disconnect_error_ends_the_judge_quietly(self, monkeypatch):
        _script(monkeypatch, ["partial"], exc=WebSocketDisconnect(code=1001))

        visit = _visit(_judge_payload())

        # the mid-stream disconnect is not an error for the learner — just ends
        assert visit.frames == [
            {"type": "started"},
            {"type": "text", "content": "partial"},
        ]
        assert visit.closed == 1000
        assert visit.account_afterwards == CALLER

    @pytest.mark.parametrize(
        ("request_sent", "frames"),
        [
            pytest.param(_judge_payload(), _answer("ok"), id="judged"),
            pytest.param(
                _judge_payload(question="  "),
                [{"type": "error", "content": "Question is required"}],
                id="no-question",
            ),
            pytest.param(
                "{not json", [{"type": "error", "content": "Invalid request"}], id="invalid-json"
            ),
            pytest.param(
                _judge_payload(user_answer="   "),
                [
                    {
                        "type": "error",
                        "content": "No answer to judge — submit a typed answer or attach an image.",
                    }
                ],
                id="no-answer",
            ),
        ],
    )
    def test_cleanup_failures_are_swallowed(self, raising_reset, request_sent, frames):
        visit = _visit(request_sent, close_fails=True)

        assert visit.frames == frames
        raising_reset.assert_called_once()

    def test_disconnect_before_request_returns_without_llm_call(self, judge_model):
        visit = _visit(None)

        assert visit.accepted is True
        assert visit.frames == []
        assert judge_model.requests == []

    def test_disconnect_before_request_resets_the_connected_account(self, judge_model, monkeypatch):
        from deeptutor.access import account

        reset = MagicMock()
        monkeypatch.setattr(account, "reset_current_user", reset)

        visit = _visit(None)

        assert visit.accepted is True
        assert visit.frames == []
        reset.assert_called_once()
