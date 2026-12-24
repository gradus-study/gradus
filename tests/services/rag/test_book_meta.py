"""Unit tests for deeptutor.services.rag.book_meta (synthetic strings only)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.services.rag import book_meta as bm

A13 = "9787111000013"


def test_find_isbns_detail_flags_keyword_and_bare():
    d = bm.find_isbns_detail("ISBN 978-7-111-00001-3 " + "。" * 40 + " 9787543000179")
    assert [(x["isbn"], x["keyword"]) for x in d] == [(A13, True), ("9787543000179", False)]


def test_find_isbns_ignores_trailing_year_after_isbn10():
    assert bm.find_isbns("ISBN 7-111-00005-6 2019", require_keyword=True) == ["9787111000051"]


def test_find_isbns_bare_ten_digit_not_accepted_without_keyword():
    assert bm.find_isbns("see 7-111-00005-6 here") == []


def test_find_isbns_fullwidth_digits():
    assert bm.find_isbns("ＩＳＢＮ：９７８－７－１１１－００００１－３", require_keyword=True) == [A13]


def test_find_isbns_bad_13_not_rescued_by_inner_isbn10():
    assert bm.find_isbns("ISBN 978 7 111 00001 4") == []


def test_parse_cip_wrapped_real_style_block():
    text = (
        "图书在版编目（CIP）数据\n系统学/甲乙，丙丁主编.  --  10 版.\n北京：某某出版社，2024.  7.\n"
        "ISBN\n978-7-111-00001-3\n"
    )
    d = bm.parse_cip(text)
    assert d["title"] == "系统学"
    assert d["authors"] == ["甲乙", "丙丁"]
    assert d["publisher"] == "某某出版社"
    assert d["edition"] == "10"
    assert d["year"] == "2024"
    assert d["isbn"] == A13


def test_parse_cip_header_not_in_title_and_cjk_spacing_removed():
    d = bm.parse_cip("图书在版编目(CIP)数据 虚构学 / 张三主编. -- 北京: 某 某出版社, 2020.1")
    assert d["title"] == "虚构学"
    assert d["publisher"] == "某某出版社"


def test_find_dois_lowercase_and_trailing_punct_stripped():
    t = "doi: 10.1016/J.Cell.2024.01.001. and https://doi.org/10.1000/ABC-12)."
    assert bm.find_dois(t) == ["10.1016/j.cell.2024.01.001", "10.1000/abc-12"]


def test_clean_filename_segments_with_isbn_and_author():
    d = bm.clean_filename("Fake Title -- Zhang San主编; Li Si -- Press -- isbn13 9787111000013 -- abc.pdf")
    assert d["title"] == "Fake Title"
    assert d["author"] == "Zhang San"


@pytest.mark.parametrize(
    ("name", "title", "author"),
    [
        ("Fake Optics (Jane Doe) (books.example.test).pdf", "Fake Optics", "Jane Doe"),
        ("Fake Optics (Jane Doe) (X-Library).pdf", "Fake Optics", "Jane Doe"),
        ("Fake Optics (Jane Doe) (x-lib) (1)_origin.pdf", "Fake Optics", "Jane Doe"),
        ("虚构光学（张三）（a.example.test，b.example.test）.pdf", "虚构光学", "张三"),
        ("虚构光学 (books.example.test) (第2版).pdf", "虚构光学", None),
        ("Fake Optics (J.Smith).pdf", "Fake Optics", "J.Smith"),
        ("Fake Catalogue (British Library).pdf", "Fake Catalogue", "British Library"),
        ("The Rise of Shop.com (Jane Doe).pdf", "The Rise of Shop.com", "Jane Doe"),
        ("A History of Shop.com (1999-2005).pdf", "A History of Shop.com (1999-2005)", None),
        ("Doe et al. - 2020 - Pricing on (Shop.com).pdf", "Pricing on (Shop.com)", "Doe"),
        ("Time -- An Essay.pdf", "Time", "An Essay"),
    ],
)
def test_only_a_trailing_download_source_is_removed(name, title, author):
    cleaned = bm.clean_filename(name)
    assert (cleaned["title"], cleaned["author"]) == (title, author)


def test_clean_filename_english_edition():
    d = bm.clean_filename("Fake Book, 3rd Edition.pdf")
    assert d["edition"] == "3"
    assert d["title"] == "Fake Book"


def test_classify_literature_and_exam_prep():
    assert bm.classify_document({"source_kind": "literature"}) == "paper"
    assert bm.classify_document({"source_kind": "exam_prep"}) == "book"
    assert bm.classify_document({"source_kind": "curriculum"}) == "other"


def test_usable_pdf_title_rejects_junk_prefixes():
    assert bm.usable_pdf_title("TeX output 2020.01.01:1200") is None
    assert bm.usable_pdf_title("C:\\docs\\thing") is None


# ---------------------------------------------------------------- ISBN selection, volumes, DOI variants


def _occ(value, page, *, markers=2, where="front", qualifier=None, context="copyright", keyword=True, cip=False):
    return {"value": value, "page": page, "markers": markers, "where": where, "qualifier": qualifier,
            "context": context, "keyword": keyword, "cip": cip, "sources": ["text_layer"]}


def test_select_isbn_cip_wins():
    p, alts, rel, why = bm.select_isbn([_occ("9787111000013", 3, cip=True), _occ("9787543000179", 9, context="ad")])
    assert p == "9787111000013" and why == "cip" and rel[0]["reason"] == "ad"


def test_select_isbn_format_order_and_anchor():
    c = [_occ("9787111000013", 5, qualifier="pbk"), _occ("9787543000179", 5, qualifier="hc"),
         _occ("9791002000303", 6, markers=1)]
    p, alts, rel, why = bm.select_isbn(c)
    assert p == "9787543000179" and alts[0]["isbn"] == "9787111000013"
    assert rel == [{"isbn": "9791002000303", "reason": "other_page"}]


def test_select_isbn_back_page_never_primary_and_no_anchor():
    c = [_occ("9787111000013", 400, where="back"), _occ("9787543000179", 3, markers=3)]
    assert bm.select_isbn(c)[0] == "9787543000179"
    assert bm.select_isbn([_occ("9787111000013", 3, markers=0, context=None)])[3] == "no_anchor"


def test_select_isbn_volume_match_or_ambiguous():
    c = [_occ("9787111000013", 5, qualifier="v. 1"), _occ("9787543000179", 5, qualifier="v. 2")]
    assert bm.select_isbn(c, volume="2")[0] == "9787543000179"
    p, _, _, why = bm.select_isbn(c, volume=None)
    assert p is None and why == "ambiguous_volume"


def test_detect_volume():
    assert bm.detect_volume("虚构引论 第三卷, 基本结构.pdf") == "3"
    assert bm.detect_volume("SYNTH Volume 2.pdf") == "2"
    assert bm.detect_volume("plain.pdf") is None


def test_isbn_qualifier_and_dash_variants():
    d = bm.find_isbns_detail("ISBN 978‑7‑111‑00001‑3 (hbk) ISBN 978-7-543-00017-9 (pbk)")
    assert [(x["isbn"], x["qualifier"]) for x in d] == [("9787111000013", "hbk"), ("9787543000179", "pbk")]
    d = bm.find_isbns_detail("Print ISBN: 978-7-111-00001-3")
    assert d[0]["qualifier"] == "Print ISBN"


def test_isbn_keyword_newline_separator():
    assert bm.find_isbns("ISBN\n978-7-111-00001-3", require_keyword=True) == [A13]
    assert bm.find_isbns("ISBN 9787111000013 4", require_keyword=True) == [A13]


def test_cip_spaced_marker_and_translators():
    t = "图 书 在 版 编 目 ( C I P ) 数 据\n测试学：第3版/（美）A. Smith著；甲乙，丙丁译. -- 北京：某出版社，2020.\nISBN 978-7-111-00001-3"
    d = bm.parse_cip(t)
    assert d["title"] == "测试学" and d["title_edition"] == "3" and d["edition"] == "3"
    assert d["translators"] == ["甲乙", "丙丁"]
    assert d["authors_latin"] == ["A. Smith"] and d["isbn"] == A13


def test_cip_unparsed_flag():
    d = bm.parse_cip("图书在版编目（CIP）数据 无法解析")
    assert d is not None and d["unparsed"] is True


def test_filename_new_cases():
    f = bm.clean_filename
    assert f("1.Title Here.pdf")["ordinal"] is None
    assert f("Title_251201_142436 (1).pdf")["title"] == "Title"
    assert f("Paper Name_632e97c9.pdf")["title"] == "Paper Name"
    d = f("Synthetic Processes - Jane Q. Sample.pdf")
    assert d["title"] == "Synthetic Processes" and d["author"] == "Jane Q. Sample"
    d = f("Algebra, Second Edition (Jane Sample).pdf")
    assert d["title"] == "Algebra" and d["edition"] == "2" and d["author"] == "Jane Sample"
    d = f("张某某_虚构生物学第5版_高等教育出版社.pdf")
    assert d["title"] == "虚构生物学" and d["author"] == "张某某" and d["edition"] == "5"
    d = bm.clean_filename_extra("Sample 等 - 2024 - A cell state.pdf")
    assert d["author"] == "Sample" and d["year"] == "2024" and d["title"] == "A cell state"
    assert f("electrobook-(4th ed).pdf")["title"] == "electrobook"


def test_usable_title_new_rules():
    u = bm.usable_pdf_title
    assert u("Cell/Metabolism review of things") == "Cell/Metabolism review of things"
    for s in ["1..13", "<untitled>", "front material", "alldatasheet.com", "Foo eBook-LiB", "x.book",
              "0123456789abcdef0123"]:
        assert u(s) is None, s
    assert u("A &amp; B Theory") == "A & B Theory"


def test_dois_priority_and_cleaning():
    prim, c = bm.select_dois("", ["Preprint doi:10.1101/2024.01.01.123456\nPublished doi:10.1016/j.cell.\n2024.01.001\n"])
    assert prim == "10.1016/j.cell.2024.01.001"
    prim, _ = bm.select_dois("doi 10.1000/meta.1", ["10.1000/other.2"])
    assert prim == "10.1000/meta.1"


def test_classify_vendor_and_subkind():
    assert bm.classify_document({"source_kind": "textbook", "raw_name": "ds999-XC7Z999.pdf"}) == "manual"
    assert bm.classify_document_detail({"source_kind": "contest"}) == ("other", "contest")
    assert bm.classify_document_detail({"kb": "kb_papers_a"}) == ("other", None)


def test_extract_candidates_note_paper_book():
    n = bm.extract_candidates(kind="note", raw_name="Fake Notes (Zed).pdf")
    assert n["citation_label"] == "Fake Notes（笔记）" and "isbn_primary" not in n
    pages = ["", "Copyright 2020 published by Fake Press\nISBN 978-7-111-00001-3 (hc)\nAll rights reserved"] + [""] * 3
    b = bm.extract_candidates(kind="book", raw_name="Fake Book.pdf", text_pages=pages)
    assert b["isbn_primary"] == A13 and b["candidates"]["isbn"][0]["page"] == 1
    p = bm.extract_candidates(kind="paper", raw_name="x.pdf", text_pages=["ISBN 978-7-111-00001-3 doi:10.1000/abc.1"])
    assert "isbn" not in p["candidates"] and p["doi_primary"] == "10.1000/abc.1"


def test_manual_fields_filename_preferred():
    f = bm.extract_manual_fields("802.99-2020.pdf", "IEEE Std 802.99-2016 amended")
    assert f["doc_number"]["value"] == "IEEE Std 802.99-2020" and f["doc_number"]["source"] == "filename"
    g = bm.extract_manual_fields("ug999_7Series.pdf", "UG999 (v1.12.1) March 3, 2018 Xilinx")
    assert g["doc_number"]["value"] == "UG999" and g["vendor"]["value"] == "Xilinx"
    assert g["revision"]["value"] == "v1.12.1"


def test_set_isbn_never_primary():
    c = [_occ("9787111000013", 5, qualifier="set"), _occ("9787543000179", 5, qualifier="pbk")]
    p, _, rel, _ = bm.select_isbn(c)
    assert p == "9787543000179" and {"isbn": "9787111000013", "reason": "set_isbn"} in rel
    p, _, rel, why = bm.select_isbn([_occ("9787111000013", 5, qualifier="(set)")])
    assert p is None and rel[0]["reason"] == "set_isbn"
    d = bm.find_isbns_detail("ISBN 978-7-111-00001-3 (set) 套装 ISBN 978-7-543-00017-9 for the set")
    assert [bm.qualifier_class(x["qualifier"]) for x in d] == ["set", "set"]


def test_back_page_without_copyright_text_is_reference_not_primary():
    pages = ["", "x"] + [""] * 20 + ["Bibliography\nAddison-Wesley Publisher Press ISBN 0-201-51459-1\n"]
    b = bm.extract_candidates(kind="book", raw_name="B.pdf", text_pages=pages, front=3, back=2)
    assert b["isbn_primary"] is None and b["isbn_selection_reason"] == "no_anchor"
    assert "isbn_no_anchor" in b["review"] and "isbn_back_only" not in b["review"]


# ---------------------------------------------------------------- DOI joins, CIP guards, vendor revisions


def test_doi_join_never_glues_words():
    assert bm.find_dois("doi: 10.1016/j.cell.2023.12.013.\nauthor manuscript") == ["10.1016/j.cell.2023.12.013"]
    assert bm.find_dois("10.1158/0008-5472.can-17-\n1724 x") == ["10.1158/0008-5472.can-17-1724"]
    assert bm.find_dois("10.1101/gad.189051.\nGenes Dev") == ["10.1101/gad.189051"]
    assert bm.find_dois("10.1172/jci.insight.192658.\ntumor growth") == ["10.1172/jci.insight.192658"]
    assert bm.find_dois("10.1158/1078-0432.ccr-1/-/dcsupplemental.Published") == ["10.1158/1078-0432.ccr-1"]
    assert bm.find_dois("10.1016/j.x.2023.01.\n002 end") == ["10.1016/j.x.2023.01.002"]


def test_cip_sanity_guard():
    long_title = "很" * 70
    d = bm.parse_cip(f"图书在版编目（CIP）数据\n{long_title}/甲乙主编. -- 北京：某出版社，2020.")
    assert d["unparsed"] is True
    d = bm.parse_cip("图书在版编目（CIP）数据\n测试/一个非常非常非常非常非常长的作者名字出现在这里主编. -- 北京：某出版社，2020.")
    assert d["unparsed"] is True
    d = bm.parse_cip("图书在版编目（CIP）数据\n测试/甲乙 主编. -- 北京：某出版社，2020. www.example.com")
    assert d["unparsed"] is False  # URL outside the parsed fields
    d = bm.parse_cip("图书在版编目（CIP）数据\nIntro/A B Smith. -- Beijing: Press, 2020.")
    assert d is None or d["unparsed"] is True or all(len(a) > 1 for a in d["authors"])


def test_cip_revisers_and_edition_conflict():
    d = bm.parse_cip("图书在版编目（CIP）数据\n测试学：第3版/甲乙著；丙丁修订. -- 2版. -- 北京：某出版社，2020.")
    assert d["authors"] == ["甲乙"] and d["revisers"] == ["丙丁"]
    assert d["edition"] == "2" and d["title_edition"] == "3" and d["edition_conflict"] is True


def test_cip_unparsed_reported_for_review():
    pages = ["图书在版编目（CIP）数据\n" + "很" * 70 + "/甲乙主编. -- 北京：某出版社，2020.\nISBN 978-7-111-00001-3"]
    r = bm.extract_candidates(kind="book", raw_name="B.pdf", text_pages=pages)
    assert "cip_unparsed" in r["review"] and "cip" not in r["candidates"]
    assert r["candidates"]["cip_unparsed"][0]["confidence"] == "low"


def test_manual_vendor_revision_rules():
    f = bm.extract_manual_fields("random.pdf", "This Revision of the review of ISED N Rev iew\nAbout Rev N")
    assert "revision" not in f and "vendor" not in f
    g = bm.extract_manual_fields("random.pdf", "Revision B\n© 2020 Texas Instruments Incorporated")
    assert g["revision"]["value"] == "B" and g["vendor"]["value"] == "Texas Instruments"
    h = bm.extract_manual_fields("pg999-7series.pdf", "mentions Intel and AMD in passing")
    assert h["vendor"]["value"] == "Xilinx" and h["subkind"] == "pg"
    assert bm.extract_manual_fields("802.99-2020.pdf", "")["subkind"] == "std"
    assert bm.extract_manual_fields("x_datasheet.pdf", "")["subkind"] == "datasheet"


def test_doi_control_chars_stripped():
    assert bm.find_dois("10.1073/pnas.2415557122\x08 next") == ["10.1073/pnas.2415557122"]


# ---------------------------------------------------------------- follow-ups


def test_doi_supplement_suffix_stripped():
    prim, c = bm.select_dois("", ["doi:10.1172/jci.insight.192658ds1 and 10.1172/jci.insight.192658"])
    assert prim == "10.1172/jci.insight.192658" and len(c) == 1
    prim, _ = bm.select_dois("", ["doi:10.1172/jci.insight.555ds2"])
    assert prim == "10.1172/jci.insight.555"
    prim, _ = bm.select_dois("", ["doi:10.1000/abc.ds1"])
    assert prim == "10.1000/abc.ds1"


def test_low_confidence_later_page_doi_not_primary_when_others_exist():
    prim, c = bm.select_dois("", ["no doi here", "10.1038/s41568-019-0226-5", "10.1000/x.2"])
    assert prim is None and len(c) == 2
    prim, _ = bm.select_dois("", ["no doi here", "10.1038/s41568-019-0226-5"])
    assert prim == "10.1038/s41568-019-0226-5"
    r = bm.extract_candidates(kind="paper", raw_name="p.pdf", text_pages=["x", "10.1038/s41568-019-0226-5", "10.1000/x.2"])
    assert r["doi_primary"] is None and "doi_uncertain" in r["review"]


def test_maxim_vendor_prefix():
    assert bm.extract_manual_fields("MAX9999.pdf", "")["vendor"]["value"] == "Maxim Integrated"
