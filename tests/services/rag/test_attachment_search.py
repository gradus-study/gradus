# MIT-licensed project file (not derived from DeepTutor sources).
"""Whole-sentence questions find the right page of a long attachment."""

from __future__ import annotations

import re

import pytest

from deeptutor.services.path_service import PathService
from deeptutor.services.rag import attachments
from tests.services.rag.long_attachment import (
    CROSS_QUESTIONS,
    EN_QUESTIONS,
    OFF_TOPIC_QUESTIONS,
    PAGES,
    ZH_QUESTIONS,
    store_attachment,
)


@pytest.fixture(autouse=True)
def stored(monkeypatch, tmp_path, library_search):
    paths = PathService(workspace_root=tmp_path)
    monkeypatch.setattr(attachments, "get_path_service", lambda: paths)
    store_attachment()


def pages(query, **kwargs):
    rows = attachments.search_attachment_chunks("session-1", query, **kwargs)
    return [row["page_index"] for row in rows]


@pytest.mark.parametrize("question,page", [*ZH_QUESTIONS.items(), *EN_QUESTIONS.items()])
def test_whole_sentences_recall_their_page(question, page):
    assert page in pages(question)


@pytest.mark.parametrize("question", OFF_TOPIC_QUESTIONS)
def test_connecting_words_alone_match_nothing(question):
    assert pages(question) == []


def test_further_queries_reach_the_other_language():
    assert 16 not in pages("卡尔曼滤波怎么结合预测和测量")
    assert 16 in pages(["卡尔曼滤波怎么结合预测和测量", "Kalman filter prediction measurement"])


def test_a_question_in_the_other_language_needs_keywords_or_the_whole_file():
    """The text index alone finds only the questions that share a name with the page."""
    alone = keywords = whole = 0
    for question, (page, terms) in CROSS_QUESTIONS.items():
        alone += page in pages(question)
        keywords += page in pages([question, terms])
        rest = attachments.other_language_passages("session-1", question)
        whole += page in {row["page_index"] for row in rest}
    assert alone <= keywords
    assert keywords == whole == len(CROSS_QUESTIONS)


def test_the_passages_in_the_other_language_are_told_apart():
    def rest(question, session_id="session-1", **kwargs):
        rows = attachments.other_language_passages(session_id, question, **kwargs)
        return [row["page_index"] for row in rows]

    assert rest("什么是频谱泄漏") == list(range(15, 30))
    assert rest("解释一下 Kalman filter") == list(range(15, 30))
    assert rest("What is the Kalman filter?") == list(range(15))
    held = ["attachment:a1:15:0"]
    assert rest("什么是频谱泄漏", exclude_chunk_ids=held) == list(range(16, 30))
    assert rest("什么是频谱泄漏", "") == rest("什么是频谱泄漏", "session-2") == []


def test_rows_are_unscored_unique_limited_and_excludable():
    rows = attachments.search_attachment_chunks("session-1", ["频谱泄漏", "信号截断"], top_k=2)
    assert len({row["chunk_id"] for row in rows}) == len(rows) == 2
    assert {
        key: rows[0][key]
        for key in (
            "chunk_id",
            "text",
            "attachment_id",
            "page_index",
            "page",
            "document_key",
            "title",
        )
    } == {
        "chunk_id": "attachment:a1:0:0",
        "text": PAGES[0],
        "attachment_id": "a1",
        "page_index": 0,
        "page": 1,
        "document_key": "a1",
        "title": "lecture.pdf",
    }
    assert 0 not in pages("频谱泄漏", exclude_chunk_ids=["attachment:a1:0:0"])


def test_other_conversations_neither_leak_nor_influence_the_order():
    before = pages("什么是频谱泄漏")
    store_attachment(["频谱泄漏 " * 50] * 40, session_id="session-2", attachment_id="b1")
    assert pages("什么是频谱泄漏") == before
    assert attachments.search_attachment_chunks("session-3", "频谱泄漏") == []


def test_state_counts_unread_files():
    state = attachments.AttachmentSearchState
    assert attachments.attachment_search_state("session-1") == state(len(PAGES))
    store_attachment(attachment_id="a2", state="failed")
    store_attachment(attachment_id="a3", state="pending")
    store_attachment(attachment_id="a4", state="parsing")
    assert attachments.attachment_search_state("session-1") == state(len(PAGES), 2, 1)
    assert attachments.attachment_search_state("session-3") == state()


@pytest.mark.parametrize(
    "question,searched",
    [
        ("What is CAN?", "CAN"),
        ("AM 和 FM 的区别", "AM FM 区别"),
        ("NOT gate and OR gate", "NOT gate OR gate"),
        ("IT 是什么", "IT"),
        ("WHAT IS THE FOURIER TRANSFORM", "FOURIER TRANSFORM"),
        ("CAN I", "CAN I"),
        ("吗啡的作用", "吗啡 作用"),
        ("酒吧噪声大吗？", "酒吧噪声大"),
        ("这是极点吧，那零点呢？", "这是极点 那零点"),
        ("目的基因的扩增", "目的基因 扩增"),
        ("是什么呢？", "是什么呢"),
        ("How is it?", "How is it"),
    ],
)
def test_names_survive_the_removal_of_connecting_words(question, searched):
    left = re.sub(r"[\s？，?和]+", " ", attachments._search_text(question)).strip()
    assert left == searched


def test_abbreviations_and_medical_terms_find_their_page():
    store_attachment(
        ["CAN 总线用差分信号传输。", "AM 调制改变载波幅度。", "吗啡是一种镇痛药。"],
        session_id="session-2",
        attachment_id="b1",
    )

    def found(question):
        rows = attachments.search_attachment_chunks("session-2", question)
        return [row["page_index"] for row in rows]

    assert found("What is CAN?") == [0]
    assert found("AM 和 FM 的区别")[0] == 1
    assert found("吗啡的作用") == [2]


def test_keyword_recall_searches_all_indexed_files(monkeypatch):
    monkeypatch.setattr(attachments, "MAX_SEARCHED_PASSAGES", 3)
    store_attachment(["旧的频谱泄漏"], attachment_id="z-older")
    store_attachment(["频谱泄漏 一", "窗函数", "采样", "频谱泄漏 四"], attachment_id="b-newer")
    rows = attachments.search_attachment_chunks("session-1", "频谱泄漏")
    assert {("z-older", 0), ("b-newer", 0), ("b-newer", 3)} <= {
        (row["attachment_id"], row["page_index"]) for row in rows
    }
