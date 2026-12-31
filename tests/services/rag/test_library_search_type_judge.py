# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType, RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import (
    JevJudge,
    TypeAnswerParser,
    TypeQuestionBuilder,
)
from deeptutor.services.rag.pipelines.library_search.prompt_pack import LibrarySearchPrompts

KEY = "synthetic-type-judge-key"
STATE_NOTICE = LibrarySearchPrompts.state_notice()


class _JevServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *args: Any) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", "0") or 0)
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
                owner.requests.append({"body": body, "raw": raw})
                answers: dict[str, Any] = {}
                for key in body["questions"]:
                    if key.startswith("item"):
                        answers[key] = {"score": 2.5}
                    elif key == "type1":
                        answers[key] = {"choice": ChunkType.THEOREM_STATEMENT}
                    else:
                        answers[key] = {"choice": "无效类型"}
                payload = json.dumps({"answers": answers}, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/decisions"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


@pytest.fixture
def jev_server():
    server = _JevServer()
    try:
        yield server
    finally:
        server.close()


def _judge(server: _JevServer) -> JevJudge:
    return JevJudge(
        LibrarySearchConfig(
            jev_url=server.url,
            jev_api_key_env="TYPE_JUDGE_KEY",
            jev_model="synthetic/type-judge",
            judge_timeout_seconds=1.0,
            type_scheme="choice_rel",
            type_threshold=0.5,
        ),
        environ={"TYPE_JUDGE_KEY": KEY},
    )


def test_question_builder_uses_exact_eight_choice_labels() -> None:
    question = TypeQuestionBuilder().build([2, 5])["type2"]
    assert question["type"] == "choice"
    assert question["instructions"] == "这条资料在教材中属于哪一类片段？只看这条资料本身承担的角色。"
    assert list(question["criteria"]) == list(ChunkType.ALL)
    assert question["criteria"][ChunkType.THEOREM_STATEMENT] == (
        "定理/命题/引理/公式/定律的陈述本身（不含完整证明）"
    )
    assert question["criteria"][ChunkType.OTHER] == (
        "目录、前言、参考文献、导语、综述等以上都不是"
    )


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"choice": ""},
        {"choice": "定理"},
        {"choice": 3},
    ],
)
def test_type_answer_parser_rejects_missing_empty_and_invalid_choices(
    answer: object,
) -> None:
    answers = {} if answer is None else {"type1": answer}
    assert TypeAnswerParser().parse(answers, [1]) == {1: None}


def test_noul_answers_use_threshold_matches_and_fallback_to_best_label() -> None:
    parser = TypeAnswerParser()
    labels = ChunkType.ALL
    selected_answers = {
        f"noul4_{index}": {"noul": 0.8 if label == ChunkType.PROOF else 0.2}
        for index, label in enumerate(labels)
    }
    fallback_answers = {
        f"noul5_{index}": {"noul": 0.3 if index in (0, 1) else None}
        for index, _label in enumerate(labels)
    }

    parsed = parser.parse_labels(
        {**selected_answers, **fallback_answers, "noul6_0": {"noul": "invalid"}},
        [4, 5, 6],
        scheme="noul",
        threshold=0.5,
    )

    assert parsed[4].labels == [ChunkType.PROOF]
    assert parsed[4].confidences == [0.8]
    assert parsed[5].labels == [labels[0]]
    assert parsed[5].confidences == [0.3]
    assert parsed[6].labels == []


def test_type_answer_parser_removes_other_when_specific_label_is_present() -> None:
    parsed = TypeAnswerParser().parse_labels(
        {
            "type1": {
                "probabilities": {
                    ChunkType.OTHER: 0.9,
                    ChunkType.DEFINITION: 0.7,
                }
            }
        },
        [1],
        scheme="choice_rel",
        threshold=0.5,
    )

    assert parsed[1].labels == [ChunkType.DEFINITION]
    assert parsed[1].confidences == [0.7]


def test_intent_none_request_bytes_keep_the_expected_wire_shape(jev_server) -> None:
    judge = _judge(jev_server)
    result = asyncio.run(judge.score("eigenvalue", ["first chunk", "second chunk"]))

    instruction = (
        "学生靠这条资料真正弄懂这个问题的概率有多大。"
        "判据是有没有讲清楚、有没有推导或解释，不是与问题表面有多相关；"
        "只给习题、答案、目录或页码的低分。"
    )
    expected = json.dumps(
        {
            "model": "synthetic/type-judge",
            "state": (
                f"{STATE_NOTICE}\n教学目标：eigenvalue\n\n候选资料（编号）：\n"
                "1) first chunk\n2) second chunk"
            ),
            "questions": {
                "item1": {
                    "type": "score",
                    "instructions": f"第 1 条资料：{instruction}",
                    "criteria": ["没用（帮不上）", "帮助很小", "有些帮助", "能解决问题"],
                },
                "item2": {
                    "type": "score",
                    "instructions": f"第 2 条资料：{instruction}",
                    "criteria": ["没用（帮不上）", "帮助很小", "有些帮助", "能解决问题"],
                },
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    assert jev_server.requests[0]["raw"] == expected
    assert result.types == [None, None]


def test_type_questions_share_the_same_physical_request(jev_server) -> None:
    intent = RetrievalIntent(
        intent_id="work_proof",
        intent_text="完成定理证明",
        required_types=(ChunkType.THEOREM_STATEMENT, ChunkType.PROOF),
    )
    result = asyncio.run(
        _judge(jev_server).score(
            "prove it",
            ["theorem statement", "worked example"],
            intent=intent,
            type_flags=[True, False],
        )
    )

    assert len(jev_server.requests) == 1
    body = jev_server.requests[0]["body"]
    assert body["state"] == (
        f"{STATE_NOTICE}\n"
        "教学目标：prove it\n"
        "检索意图：完成定理证明\n"
        "所需片段类型：定理陈述、证明\n\n"
        "候选资料（编号）：\n"
        "1) theorem statement\n"
        "2) worked example"
    )
    assert list(body["questions"]) == ["item1", "item2", "type1"]
    assert result.scores == [2.5, 2.5]
    assert result.types == [ChunkType.THEOREM_STATEMENT, None]


def test_intent_lines_are_counted_in_4000_char_batching() -> None:
    intent = RetrievalIntent(
        intent_id="long_intent",
        intent_text="x" * 400,
        required_types=(ChunkType.DEFINITION, ChunkType.THEOREM_STATEMENT),
    )
    candidates = [f"candidate-{index:02d} " + "y" * 690 for index in range(12)]
    flags = [index % 2 == 0 for index in range(len(candidates))]
    batches = JevJudge._batch_slices(
        "q",
        candidates,
        intent=intent,
        type_flags=flags,
    )

    assert len(batches) > 1
    observed_flags: list[bool] = []
    for batch, batch_flags in batches:
        assert len(JevJudge._state("q", batch, intent)) <= 4000
        observed_flags.extend(batch_flags)
    assert observed_flags == flags


def test_all_cache_hits_leave_only_score_questions_in_the_request(jev_server) -> None:
    intent = RetrievalIntent(
        intent_id="explain_definition",
        required_types=(ChunkType.DEFINITION,),
    )
    result = asyncio.run(
        _judge(jev_server).score(
            "q",
            ["cached one", "cached two"],
            intent=intent,
            type_flags=[False, False],
        )
    )
    assert list(jev_server.requests[0]["body"]["questions"]) == ["item1", "item2"]
    assert result.types == [None, None]


def test_invalid_type_choice_is_missing_but_score_request_succeeds(jev_server) -> None:
    intent = RetrievalIntent(intent_id="explain_definition")
    result = asyncio.run(
        _judge(jev_server).score(
            "q",
            ["first", "second"],
            intent=intent,
            type_flags=[True, True],
        )
    )
    assert len(jev_server.requests) == 1
    assert result.scores == [2.5, 2.5]
    assert result.types == [ChunkType.THEOREM_STATEMENT, None]


@pytest.mark.parametrize("hit_offset", [3500, 7000])
def test_oversized_candidate_keeps_the_query_hit_inside_a_fitting_window(
    jev_server,
    hit_offset: int,
) -> None:
    key_sentence = (
        "留数定理：设函数在闭周线内除有限个孤立奇点外解析，"
        "则围道积分等于各奇点留数之和。"
    )
    candidate = "甲" * hit_offset + key_sentence + "乙" * 500
    result = asyncio.run(
        _judge(jev_server).score(
            "留数定理",
            [candidate],
            intent=RetrievalIntent(intent_id="oversized_query_hit"),
            type_flags=[True],
        )
    )

    assert len(jev_server.requests) == 1
    state = jev_server.requests[0]["body"]["state"]
    assert len(state) <= 4000
    assert key_sentence in state
    assert result.scores == [2.5]
    assert result.types == [ChunkType.THEOREM_STATEMENT]


def test_oversized_candidate_without_query_hit_keeps_the_beginning(
    jev_server,
) -> None:
    candidate = "开头保留" + "甲" * 6000 + "尾部丢弃"
    result = asyncio.run(
        _judge(jev_server).score(
            "留数定理",
            [candidate],
            intent=RetrievalIntent(intent_id="oversized_no_hit"),
        )
    )

    assert len(jev_server.requests) == 1
    state = jev_server.requests[0]["body"]["state"]
    assert len(state) <= 4000
    assert "1) 开头保留" in state
    assert "尾部丢弃" not in state
    assert result.scores == [2.5]


def test_candidate_fitting_without_a_window_keeps_the_full_state_bytes(
    jev_server,
) -> None:
    intent = RetrievalIntent(
        intent_id="fitting_candidate",
        intent_text="保持完整候选",
        required_types=(ChunkType.DEFINITION,),
    )
    candidate = "留数定理前文" + "甲" * 3000 + "留数定理关键句"
    result = asyncio.run(
        _judge(jev_server).score(
            "留数定理",
            [candidate],
            intent=intent,
        )
    )

    assert len(jev_server.requests) == 1
    assert jev_server.requests[0]["body"]["state"] == (
        f"{STATE_NOTICE}\n"
        "教学目标：留数定理\n"
        "检索意图：保持完整候选\n"
        "所需片段类型：定义\n\n"
        "候选资料（编号）：\n"
        f"1) {candidate}"
    )
    assert result.scores == [2.5]


def test_intent_without_required_types_marks_candidates_unconstrained(jev_server) -> None:
    intent = RetrievalIntent(intent_id="broad_explanation", intent_text="解释背景")

    asyncio.run(_judge(jev_server).score("question", ["synthetic passage"], intent=intent))

    state = jev_server.requests[0]["body"]["state"]
    assert "检索意图：解释背景" in state
    assert "所需片段类型：不限" in state
