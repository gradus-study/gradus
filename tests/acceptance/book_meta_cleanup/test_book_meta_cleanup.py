"""书目数据清理门禁（DeepTutor 侧：merge_document 与 build_bib）。

只用合成候选与合成 Open Library 记录，离线，不联网，不调用 LLM，不读取书籍正文。
导入在测试内完成，每个测试单独报告缺失的接口。

接口契约（名称固定）：

1. deeptutor/services/rag/book_meta_merge.py
   merge_document(cand_doc, *, ol_record=None, cr_record=None) -> dict
       fields[<键>]["value"] 为字段值；新增键 fields["publish_place_display"]。
2. deeptutor/services/rag/book_meta_publish.py
   build_bib(merged_doc) -> dict
       bib 键集合须包含 publish_place_display。None 与空值省略。

说明：
- publish_place 与 publish_place_display：两者在本门禁中均取规范化后的首城市，
  如 “Cambridge; New York” 得 “Cambridge”。
- 书名内嵌的卷号标记拆到 volume 字段，书名只保留共同题名（GB/T 7714—2015 §7.2.3 示例 5）。
- 版次来源仅采用已接受的 Open Library 记录。
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib
import json
import socket

import httpx
import pytest

# Synthetic identifiers. ISBN-13 check digits verified. No real books.
ISBN_A = "9787111000013"


def _merge():
    return importlib.import_module("deeptutor.services.rag.book_meta_merge")


def _publish():
    return importlib.import_module("deeptutor.services.rag.book_meta_publish")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by the BOOK-META-DATA gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


@pytest.fixture(autouse=True)
def _no_http_client(monkeypatch):
    built: list = []

    def _boom(*args, **kwargs):
        built.append((args, kwargs))
        raise AssertionError("BOOK-META-DATA gate: an httpx client was constructed")

    monkeypatch.setattr(httpx, "Client", _boom)
    monkeypatch.setattr(httpx, "AsyncClient", _boom)
    monkeypatch.setattr(httpx, "HTTPTransport", _boom)
    yield built
    assert built == [], f"httpx client constructed: {built!r}"


# ---------------------------------------------------------------- synthetic fixtures


def _cip(title, *, authors=(), publisher=None, edition=None, year=None, place=None, isbn=ISBN_A):
    """CIP candidate shape as merge_document reads it (``place`` is the CIP publish place)."""
    return {
        "title": title,
        "authors": list(authors),
        "authors_latin": [],
        "publisher": publisher,
        "edition": edition,
        "year": year,
        "place": place,
        "isbn": isbn,
        "translators": [],
        "revisers": [],
        "authors_et_al": False,
        "translators_et_al": False,
        "title_edition": None,
        "unparsed": False,
        "edition_conflict": False,
        "page": 3,
        "source": "synthetic_cip",
        "confidence": "high",
    }


def _book_doc(title="Synthetic Alpha", *, path="synthetic/g-book.pdf", cip=None, volume=None,
              isbn=ISBN_A, filename_author=None, raw_name=None):
    cands = {
        "filename_title": [{"value": title, "source": "filename", "confidence": "medium"}],
        "isbn": (
            [{"value": isbn, "source": "text_layer", "cip": cip is not None, "confidence": "high"}]
            if isbn else []
        ),
    }
    if cip is not None:
        cands["cip"] = [cip]
    if filename_author:
        cands["filename_author"] = [{"value": filename_author, "source": "filename", "confidence": "medium"}]
    return {
        "source_path": path,
        "kb": "kb_textbooks",
        "kind": "book",
        "source_kind": "textbook",
        "language": None,
        "discipline": "math",
        "volume": volume,
        "isbn_primary": isbn,
        "isbn_alternates": [],
        "doi_primary": None,
        "raw_name": raw_name,
        "review": [],
        "candidates": cands,
    }


def _ol(title, *, subtitle=None, authors=(), publishers=("OL Synthetic Press",), publish_date="2020",
        edition_name=None, publish_places=(), isbn=ISBN_A, mismatch=False):
    """Cache record shape for an Open Library hit (fields as lookup_isbn returns them)."""
    return {
        "status": "hit",
        "source": "openlibrary",
        "query_key": isbn,
        "title": title,
        "subtitle": subtitle,
        "authors": list(authors),
        "publishers": list(publishers),
        "publish_places": list(publish_places),
        "publish_date": publish_date,
        "edition_name": edition_name,
        "by_statement": None,
        "number_of_pages": 300,
        "isbn_13": [isbn],
        "isbn_10": [],
        "isbn_mismatch": mismatch,
        "key": "/books/OL0000000M",
        "url": "https://openlibrary.org/books/OL0000000M",
        "raw": {},
    }


def _v(out, key):
    """Field value from a merged document, None when the key is absent."""
    return (out["fields"].get(key) or {}).get("value")


def _surnames(names):
    """Surname of each name: 'Last, First' keeps the part before the comma, else the last token."""
    out = []
    for n in names:
        if "," in n:
            out.append(n.split(",")[0].strip().split()[-1])
        else:
            out.append(n.split()[-1])
    return out


# ---------------------------------------------------------------- authors (rule 1)


def test_zh_book_keeps_only_cjk_part_of_mixed_author_strings():
    m = _merge()
    for mixed in ("A. I. 柯斯特利金", "A.И.柯斯特利金"):
        doc = _book_doc("合成数学引论", path="synthetic/g-zh-1.pdf",
                        cip=_cip("合成数学引论", authors=[mixed], publisher="Cip Press", year="2019"))
        out = m.merge_document(doc)
        assert _v(out, "language") == "zh"
        assert _v(out, "authors") == ["柯斯特利金"], mixed


def test_zh_book_fully_cjk_and_fully_latin_authors_untouched():
    m = _merge()
    doc = _book_doc("合成数学引论", path="synthetic/g-zh-2.pdf",
                    cip=_cip("合成数学引论", authors=["柯斯特利金", "张三", "Ada Synthetic"], publisher="Cip Press"))
    out = m.merge_document(doc)
    assert _v(out, "language") == "zh"
    assert _v(out, "authors") == ["柯斯特利金", "张三", "Ada Synthetic"]


def test_english_book_author_string_untouched():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-en-1.pdf",
                    cip=_cip("Synthetic Alpha", authors=["A. I. 柯斯特利金"], publisher="Cip Press"))
    out = m.merge_document(doc)
    assert _v(out, "language") == "en"
    assert _v(out, "authors") == ["A. I. 柯斯特利金"]


# ---------------------------------------------------------------- author order (rule 2)


def test_cip_author_order_wins_over_filename_and_openlibrary():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-order-1.pdf",
                    cip=_cip("Synthetic Alpha", authors=["Mira Alder", "Tomas Brask"], publisher="Cip Press"),
                    filename_author="Brask, Tomas; Alder, Mira")
    ol = _ol("Synthetic Alpha", authors=["Tomas Brask", "Mira Alder"])
    out = m.merge_document(doc, ol_record=ol)
    assert _surnames(_v(out, "authors")) == ["Alder", "Brask"]


def test_filename_order_wins_when_openlibrary_is_same_set():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-order-2.pdf",
                    filename_author="Brask, Tomas; Alder, Mira")
    ol = _ol("Synthetic Alpha", authors=["Mira Alder", "Tomas Brask"])  # OL order: Alder first
    out = m.merge_document(doc, ol_record=ol)
    assert out["match"]["decision"] == "accept"
    assert _surnames(_v(out, "authors")) == ["Brask", "Alder"]  # filename follows the cover


def test_openlibrary_order_kept_when_filename_set_differs():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-order-3.pdf", filename_author="Brask, Tomas")
    ol = _ol("Synthetic Alpha", authors=["Mira Alder", "Tomas Brask"])
    out = m.merge_document(doc, ol_record=ol)
    assert _surnames(_v(out, "authors")) == ["Alder", "Brask"]


# ---------------------------------------------------------------- volume (rule 3)


def test_volume_written_to_bib_as_string_when_title_has_no_marker():
    m = _publish()
    out_zh = _merge().merge_document(
        _book_doc("虚构引论", path="synthetic/g-vol-1.pdf", volume="2",
                  cip=_cip("虚构引论", authors=["张三"], publisher="Cip Press", year="2019")))
    bib = m.build_bib(out_zh)
    assert bib.get("volume") == "2" and isinstance(bib.get("volume"), str)
    out_half = _merge().merge_document(_book_doc("Synthetic Alpha", path="synthetic/g-vol-2.pdf", volume="上"))
    assert m.build_bib(out_half).get("volume") == "上"


def test_volume_split_out_of_bib_title_when_it_has_marker():
    m = _publish()
    doc = _book_doc("虚构引论 第2卷", path="synthetic/g-vol-3.pdf", volume="2",
                    cip=_cip("虚构引论 第2卷", authors=["张三"], publisher="Cip Press", year="2019"))
    bib = m.build_bib(_merge().merge_document(doc))
    assert bib.get("title") == "虚构引论"
    assert bib.get("volume") == "2"


def test_display_label_keeps_volume_once():
    merge = _merge()
    assert merge.merge_document(_book_doc("Synthetic Alpha", path="synthetic/g-vol-4.pdf", volume="2"))[
        "display_label"] == "Synthetic Alpha, Vol. 2"
    assert merge.merge_document(_book_doc("虚构引论", path="synthetic/g-vol-5.pdf", volume="2"))[
        "display_label"] == "虚构引论 第2卷"
    assert merge.merge_document(_book_doc("虚构引论 第2卷", path="synthetic/g-vol-6.pdf", volume="2"))[
        "display_label"] == "虚构引论 第2卷"


# ---------------------------------------------------------------- edition gaps (rule 4)


def test_edition_num_from_openlibrary_edition_name():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-ed-1.pdf")
    ol = _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="10th edition")
    out = m.merge_document(doc, ol_record=ol)
    assert out["match"]["decision"] == "accept"
    assert _v(out, "edition_num") == 10


def test_edition_num_from_openlibrary_subtitle_marker_when_edition_name_missing():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-ed-2.pdf")
    ol = _ol("Synthetic Alpha", subtitle="Tenth Edition", authors=["Ada Synthetic"], edition_name=None)
    out = m.merge_document(doc, ol_record=ol)
    assert out["match"]["decision"] == "accept"
    assert _v(out, "edition_num") == 10


def test_edition_num_from_raw_filename_marker_as_last_resort():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-ed-3.pdf", raw_name="Synthetic Alpha - 3rd Edition.pdf")
    out = m.merge_document(doc)
    assert _v(out, "edition_num") == 3


def test_edition_num_never_invented():
    m = _merge()
    # no edition in any source
    assert _v(m.merge_document(_book_doc("Synthetic Alpha", path="synthetic/g-ed-4.pdf")), "edition_num") is None
    # accepted record whose edition name carries no number
    ol = _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="Revised")
    out = m.merge_document(_book_doc("Synthetic Alpha", path="synthetic/g-ed-5.pdf"), ol_record=ol)
    assert out["match"]["decision"] == "accept"
    assert _v(out, "edition_num") is None


# ---------------------------------------------------------------- publish place (rule 5)


def test_place_first_of_several_and_display_in_bib():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", path="synthetic/g-place-1.pdf",
                    cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"], publisher="Cip Press",
                             place="Cambridge; New York"))
    out = m.merge_document(doc)
    assert _v(out, "publish_place") == "Cambridge"
    assert _v(out, "publish_place_display") == "Cambridge"
    bib = _publish().build_bib(out)
    assert bib.get("publish_place_display") == "Cambridge"


def test_place_brackets_slash_and_spaces_normalised():
    m = _merge()
    cases = {"[  London  ]": "London", "Hoboken / New York": "Hoboken", "Hoboken/New York": "Hoboken"}
    for raw, want in cases.items():
        doc = _book_doc("Synthetic Alpha", path="synthetic/g-place-2.pdf",
                        cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"], publisher="Cip Press", place=raw))
        out = m.merge_document(doc)
        assert _v(out, "publish_place") == want, raw
        assert _v(out, "publish_place_display") == want, raw


def test_place_us_state_dot_fixed_only_at_end():
    m = _merge()
    cases = {
        "Princeton, N.J": "Princeton, N.J.",
        "Washington, D.C": "Washington, D.C.",
        "Princeton, N.J.": "Princeton, N.J.",  # already complete
        "Princeton, NJ": "Princeton, NJ",  # not dotted, untouched
        "N.J Princeton": "N.J Princeton",  # not at the end, untouched
    }
    for raw, want in cases.items():
        doc = _book_doc("Synthetic Alpha", path="synthetic/g-place-3.pdf",
                        cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"], publisher="Cip Press", place=raw))
        out = m.merge_document(doc)
        assert _v(out, "publish_place") == want, raw
        assert _v(out, "publish_place_display") == want, raw


def test_zh_place_from_cip_only_and_never_placeholder():
    m = _publish()
    with_cip = _merge().merge_document(
        _book_doc("合成数学引论", path="synthetic/g-place-4.pdf",
                  cip=_cip("合成数学引论", authors=["张三"], publisher="Cip Press", year="2019",
                           place="北京; 上海")))
    assert _v(with_cip, "publish_place") == "北京"
    no_cip = _merge().merge_document(_book_doc("合成数学引论", path="synthetic/g-place-5.pdf"))
    assert _v(no_cip, "publish_place") is None
    bib = m.build_bib(no_cip)
    assert "publish_place" not in bib and "publish_place_display" not in bib
    assert "出版地不详" not in json.dumps(bib, ensure_ascii=False)


# ---------------------------------------------------------------- idempotency (rule 7)


def test_recleaned_data_is_unchanged_on_remerge():
    merge = _merge()
    pub = _publish()
    doc1 = _book_doc("合成数学引论", path="synthetic/g-idem-1.pdf", volume="2",
                     cip=_cip("合成数学引论", authors=["A. I. 柯斯特利金", "张三"], publisher="Cip Press",
                              edition="第2版", year="2019", place="北京; 上海"))
    out1 = merge.merge_document(doc1)
    b1 = pub.build_bib(out1)
    assert json.dumps(pub.build_bib(merge.merge_document(doc1)), sort_keys=True,
                      ensure_ascii=False) == json.dumps(b1, sort_keys=True, ensure_ascii=False)
    # feed the already-clean values back in as a candidate: nothing may change
    doc2 = _book_doc("合成数学引论", path="synthetic/g-idem-1.pdf", volume="2",
                     cip=_cip("合成数学引论", authors=_v(out1, "authors"), publisher="Cip Press",
                              edition="第2版", year="2019", place=_v(out1, "publish_place")))
    b2 = pub.build_bib(merge.merge_document(doc2))
    assert _v(out1, "authors") == ["柯斯特利金", "张三"]
    assert b2.get("authors") == b1.get("authors")
    assert b2.get("publish_place") == b1.get("publish_place") == "北京"
    assert b2.get("volume") == b1.get("volume") == "2"
    assert b2.get("edition_num") == b1.get("edition_num") == 2
