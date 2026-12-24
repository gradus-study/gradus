"""Unit tests for deeptutor.services.rag.book_meta_merge and the stage C scripts (synthetic data)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import runpy
import sys

import pytest

from deeptutor.services.rag import book_meta_lookup as lk
from deeptutor.services.rag import book_meta_merge as mm

A = "9787111000013"
B = "9787111000020"
ROOT = Path(__file__).resolve().parents[3]


def _doc(kind="book", **kw):
    d = {"source_path": "s/a.pdf", "kb": "k", "kind": kind, "language": "en", "review": [], "isbn_primary": A,
         "isbn_alternates": [], "doi_primary": None, "volume": None,
         "candidates": {"filename_title": [{"value": "Synthetic Alpha", "confidence": "medium"}]}}
    d.update(kw)
    return d


def _ol(**kw):
    r = {"status": "hit", "title": "Synthetic Alpha", "subtitle": None, "authors": [], "publishers": ["P1", "P2"],
         "publish_date": "June 3, 1998", "edition_name": None, "isbn_mismatch": False}
    r.update(kw)
    return r


def test_normalize_title_keeps_hyphenated_words_and_plain_double_hyphen():
    assert mm.normalize_title("Real-time Systems") == "real time systems"
    assert mm.normalize_title("Alpha--Beta") == mm.normalize_title("Alpha – Beta") == "alpha beta"
    assert mm.normalize_title("Alpha (x) [y] 【z】 beta") == "alpha beta"


def test_author_match_surname_comma_form_and_cjk_roles():
    assert mm.author_match(["Doe, Jane"], ["J. Doe"]) == 1.0
    assert mm.author_match(["张三 副主编"], ["张三"]) == 1.0


def test_edition_ordinal_words_and_digits():
    assert mm.edition_match("third edition", "3") == 1.0
    assert mm.edition_match("Revised edition", "2nd edition") == 1.0  # unparseable counts as missing
    assert mm.edition_match("4 ed.", "5th edition") == 0.0


def test_volume_conflict_halves_and_roman():
    cand = _doc(volume="1", candidates={"filename_title": [{"value": "Synthetic Alpha"}]})
    assert mm.score_book(cand, _ol(title="Synthetic Alpha 下册"))["volume_conflict"] is True
    assert mm.score_book(cand, _ol(title="Synthetic Alpha 上册"))["volume_conflict"] is False
    assert mm.score_book(cand, _ol(title="Synthetic Alpha, Volume II"))["volume_conflict"] is True


def test_forced_review_beats_reject_and_only_score_band_adds_ol_low_score():
    doc = _doc()
    out = mm.merge_document(doc, ol_record=_ol(title="Zzz Qqq", isbn_mismatch=True))
    assert out["match"]["decision"] == "review"
    assert "isbn_mismatch" in out["review"] and "ol_low_score" not in out["review"]
    assert out["fields"]["title"]["source"] == "filename"


def test_isbn_cell_sources():
    def occ(**kw):
        return _doc(candidates={"filename_title": [{"value": "T"}], "isbn": [dict({"value": A, "confidence": "high"}, **kw)]})

    assert mm.merge_document(occ(source="text_layer", sources=["text_layer"]))["fields"]["isbn"]["source"] == "text_layer"
    assert mm.merge_document(occ(source="ocr", sources=["ocr"]))["fields"]["isbn"]["source"] == "ocr"
    assert mm.merge_document(occ(source="filename", sources=["filename"]))["fields"]["isbn"]["source"] == "filename"
    assert mm.merge_document(occ(source="text_layer", cip=True))["fields"]["isbn"]["source"] == "cip"


def test_accepted_ol_fills_publisher_year_subtitle_and_never_openlibrary_isbn():
    out = mm.merge_document(_doc(), ol_record=_ol(subtitle="A subtitle"))
    f = out["fields"]
    assert f["publisher"]["value"] == "P1; P2" and f["year"]["value"] == 1998
    assert f["subtitle"]["value"] == "A subtitle" and f["isbn"]["source"] != "openlibrary"


def test_manual_and_other_do_not_need_a_bibliographic_source():
    for kind in ("manual", "other"):
        assert "no_bibliographic_source" not in mm.merge_document(_doc(kind))["review"]
    assert "no_bibliographic_source" in mm.merge_document(_doc("book"))["review"]


def test_book_doi_only_from_doi_candidate_and_volume_field():
    doc = _doc(isbn_primary=None, volume="2")
    doc["candidates"]["doi"] = [{"value": "10.1000/x.1"}]
    out = mm.merge_document(doc)
    assert "book_doi_only" in out["review"] and out["fields"]["volume"]["value"] == "2"


def test_paper_fallbacks_cn_first_page_then_pdf_title():
    doc = _doc("paper", isbn_primary=None, doi_primary="10.1000/x.1", candidates={
        "filename_title": [{"value": "File Title"}], "pdf_title": [{"value": "Pdf Title", "confidence": "high"}],
        "journal_cn": [{"journal": "合成学报", "year": "2019", "volume": "5", "issue": "2", "pages": "1-9"}]})
    f = mm.merge_document(doc)["fields"]
    assert f["title"]["source"] == "pdf_meta" and f["container_title"]["source"] == "cn_first_page"
    assert f["year"]["value"] == 2019 and f["doi"]["value"] == "10.1000/x.1"


def test_paper_crossref_authors_kept_as_dicts_and_reject_ignored():
    cr = {"status": "hit", "title": "Synthetic Alpha", "authors": [{"name": "Org", "org": True}], "issued_year": 2020,
          "container_title": "J", "doi": "10.1000/x.1", "volume": "1", "page": "2"}
    doc = _doc("paper", isbn_primary=None, doi_primary="10.1000/x.1")
    out = mm.merge_document(doc, cr_record=cr)
    assert out["fields"]["authors"]["value"] == [{"name": "Org", "org": True}]
    bad = mm.merge_document(doc, cr_record={**cr, "title": "Zzz Qqq", "issued_year": 1900})
    assert bad["match"]["decision"] == "reject" and bad["review"] == [] and bad["fields"]["title"]["source"] == "filename"


def test_overrides_update_label_and_ignore_unknown_paths():
    note = mm.merge_document(_doc("note"))
    out = mm.apply_overrides([note], {"s/a.pdf": {"title": "New"}, "nope": {"title": "X"}})
    assert out[0]["display_label"] == "New（笔记）" and note["display_label"] == "Synthetic Alpha（笔记）"


def _inputs(tmp_path):
    docs = [_doc(), _doc(source_path="s/b.pdf", isbn_primary=B, isbn_alternates=[])]
    cache = lk.LookupCache(tmp_path / "c.sqlite")
    cache.put("isbn", A, {"status": "hit", **_ol()})
    cache.close()
    cand = tmp_path / "c.json"
    cand.write_text(json.dumps({"documents": docs}))
    res = tmp_path / "r.json"
    res.write_text(json.dumps({"per_document": []}))  # no per-document data: fall back to the cache
    return cand, res, tmp_path / "c.sqlite"


def _run(script, args, capsys):
    path = ROOT / "scripts" / script
    old = sys.argv
    sys.argv = [str(path), *[str(a) for a in args]]
    try:
        try:
            runpy.run_path(str(path), run_name="__main__")
            code = 0
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old
    return code, capsys.readouterr()


def test_cli_falls_back_to_cache_and_reports_counts(tmp_path, capsys):
    cand, res, cache = _inputs(tmp_path)
    out = tmp_path / "o"
    code, _ = _run("book_meta_merge.py", ["--candidates", cand, "--lookup-result", res, "--cache", cache, "--out", out], capsys)
    assert code == 0
    docs = json.loads((out / "book_meta.json").read_text())["documents"]
    assert docs[0]["fields"]["publisher"]["value"] == "P1; P2"
    queue = json.loads((out / "review_queue.json").read_text())
    assert [i["source_path"] for i in queue["items"]] == ["s/b.pdf"] and "generated_at" in queue
    report = (out / "merge_report.md").read_text()
    assert "no_bibliographic_source: 1" in report and "title:" in report


def test_cli_missing_cache_and_bad_inputs_exit_2(tmp_path, capsys):
    cand, res, cache = _inputs(tmp_path)
    base = ["--candidates", cand, "--lookup-result", res, "--out", tmp_path / "o"]
    assert _run("book_meta_merge.py", [*base, "--cache", tmp_path / "none.sqlite"], capsys)[0] == 2
    cand.write_text("[]")
    assert _run("book_meta_merge.py", [*base, "--cache", cache], capsys)[0] == 2


def test_cache_records_are_not_modified(tmp_path, capsys):
    cand, res, cache = _inputs(tmp_path)
    before = lk.LookupCache(cache)
    rec = before.get("isbn", A)
    before.close()
    _run("book_meta_merge.py", ["--candidates", cand, "--lookup-result", res, "--cache", cache, "--out", tmp_path / "o"], capsys)
    after = lk.LookupCache(cache)
    assert after.get("isbn", A) == rec
    after.close()


def test_review_page_has_export_script_escaped_attributes_and_no_wildcard_bind(tmp_path, capsys):
    q = tmp_path / "q.json"
    item = mm.merge_document(_doc(source_path='s/"><script>x</script>.pdf'))
    q.write_text(json.dumps({"items": [item]}))
    code, _ = _run("book_meta_review_page.py", ["--queue", q, "--out", tmp_path / "p"], capsys)
    assert code == 0
    html = (tmp_path / "p" / "review.html").read_text()
    assert "<script>x</script>" not in html and "&lt;script&gt;x&lt;/script&gt;" in html
    assert "doExport" in html and "data-accept" in html and 'data-field="title"' in html
    assert "http://" not in html.replace("</script>", "") or "src=" not in html
    src = (ROOT / "scripts" / "book_meta_review_page.py").read_text()
    assert "0.0.0.0" not in src and '"127.0.0.1"' in src


def test_review_page_empty_queue_and_bad_queue(tmp_path, capsys):
    q = tmp_path / "q.json"
    q.write_text(json.dumps({"items": []}))
    assert _run("book_meta_review_page.py", ["--queue", q, "--out", tmp_path / "p"], capsys)[0] == 0
    assert "queue is empty" in (tmp_path / "p" / "review.html").read_text()
    q.write_text('"x"')
    assert _run("book_meta_review_page.py", ["--queue", q, "--out", tmp_path / "p2"], capsys)[0] == 2


# ---------------------------------------------------------------- junk titles and author lists
import pytest  # noqa: E402,F811


def _cands(**kw):
    c = {"filename_title": [{"value": "Operating Systems Three Easy Pieces", "confidence": "medium"}]}
    c.update(kw)
    return c


@pytest.mark.parametrize("junk", [
    "CHAPTER 1", "Contents", "STANDARDS", "How to Contact MathWorks", "A题", "第1章前言", "前言", "Preface",
    "STOCHASTIC PROCESSES:", "FROM THE", "The Art of", "The Elements of", "Introduction", "Basic Concepts",
    "\\376\\377\\000A\\000B", "Preprint - 10.2196/12345", "Slipcase for The Art of Computer Programming",
    "Boxed Set of 4 volumes", "www.example.com", "\x00\x01bad", "目录",
])
def test_junk_titles_rejected(junk):
    assert mm.is_junk_title(junk), junk


@pytest.mark.parametrize("ok", ["Algorithms", "Synthetic Algebra Done Twice", "The Art of Linear Algebra",
                                "Introduction to Algorithms", "概率论教程", "UNIX NETWORK PROGRAMMING"])
def test_real_titles_not_junk(ok):
    assert not mm.is_junk_title(ok), ok


def test_junk_pdf_title_replaced_and_disagreement_flagged_for_books_only():
    doc = _doc(candidates=_cands(pdf_title=[{"value": "CHAPTER 1", "confidence": "high"}]))
    out = mm.merge_document(doc)
    assert out["fields"]["title"]["source"] == "filename" and "title_disagreement" not in out["review"]
    doc = _doc(candidates=_cands(ocr_title=[{"value": "Totally Unrelated Heading Words", "confidence": "low"}]))
    out = mm.merge_document(doc)
    assert out["fields"]["title"]["value"] == "Operating Systems Three Easy Pieces"
    assert out["fields"]["title"]["source"] == "filename" and "title_disagreement" in out["review"]
    other = mm.merge_document({**doc, "kind": "manual"})
    assert "title_disagreement" not in other["review"] and other["fields"]["title"]["source"] == "filename"
    agree = mm.merge_document(_doc(candidates=_cands(ocr_title=[{"value": "OPERATING SYSTEMS", "confidence": "low"}])))
    assert agree["fields"]["title"]["source"] == "filename" and "title_disagreement" not in agree["review"]  # fragment


def test_hash_filename_does_not_force_disagreement():
    doc = _doc(candidates={"filename_title": [{"value": "0123456789abcdef0123456789abcdef"}],
                           "pdf_title": [{"value": "Real Book Title", "confidence": "high"}]})
    out = mm.merge_document(doc)
    assert out["fields"]["title"]["value"] == "Real Book Title" and "title_disagreement" not in out["review"]


def test_parse_segmented_filename():
    n = ("2020虚构代数辅导讲义 -- 王某某主编; 王某某 -- Di 1 ban, Xi an, 2019 -- 西安_西安交通大学出版社 -- "
         "isbn13 9787111000013 -- 0123456789abcdef0123456789abcdef -- Example Source_origin.pdf")
    a = mm.parse_segmented_filename(n)
    assert a["title"] == "2020虚构代数辅导讲义" and a["authors"] == ["王某某"] and a["edition"] == 1
    assert a["year"] == 2019 and a["publisher"] == "西安交通大学出版社" and a["place"] == "Xi an"
    assert mm.parse_segmented_filename("plain name.pdf") == {}
    doc = _doc(raw_name=n)
    f = mm.merge_document(doc)["fields"]
    assert f["publisher"]["source"] == "filename" and f["year"]["value"] == 2019
    assert f["authors"]["value"] == ["王某某"] and f["edition_num"]["value"] == 1


def test_normalize_title_keeps_plus_and_hash():
    assert mm.normalize_title("C++ Primer") == "c++ primer"
    assert mm.normalize_title("C# in Depth") == "c# in depth"
    assert mm.title_similarity("C Programming", "C++ Programming") < 1.0


def test_split_authors_variants():
    assert mm.split_authors("A One; B Two & C Three, D Four and E Five") == (
        ["A One", "B Two", "C Three", "D Four", "E Five"], False)
    assert mm.split_authors("[美] 张三 著、李四 译，王五 等")[0] == ["张三", "李四", "王五"]
    names, et = mm.split_authors("Sartaj Sahni, Ellis Horowitz etc.")
    assert names == ["Sartaj Sahni", "Ellis Horowitz"] and et is True
    assert mm.split_authors("Jane Doe; PDF Desk; www.x.com; X-Library; books.example.test")[0] == ["Jane Doe"]
    assert mm.split_authors("Gast et al.") == (["Gast"], True)


def test_filename_authors_stored_as_separate_names_and_et_al():
    doc = _doc(candidates=_cands(filename_author=[{"value": "A One, B Two etc."}]))
    f = mm.merge_document(doc)["fields"]
    assert f["authors"]["value"] == ["A One", "B Two"] and f["authors_et_al"]["value"] is True


def test_volume_unverified_forces_review_and_offers_title_only():
    doc = _doc(volume="2", page_count=500, candidates=_cands(
        filename_title=[{"value": "Synthetic Alpha"}], cip=None))
    ol = _ol(authors=["Z Author"], publishers=["Pub"], publish_date="2001", number_of_pages=480)
    out = mm.merge_document(doc, ol_record=ol)
    assert "volume_unverified" in out["review"] and out["match"]["volume_unverified"] is True
    f = out["fields"]
    assert f["title"]["source"] == "openlibrary" and f["title"]["confidence"] == "low"
    assert f["publisher"]["value"] is None and f["year"]["value"] is None and f["authors"]["value"] is None
    assert out["display_label"] == "Synthetic Alpha, Vol. 2"
    # verified volume: no reason; page count off by more than 25 percent: reason again
    ok = mm.score_book(_doc(volume="2", page_count=500), _ol(edition_name="Vol. 2", number_of_pages=480))
    assert ok["volume_unverified"] is False and ok["decision"] == "accept"
    bad = mm.score_book(_doc(volume="2", page_count=900), _ol(edition_name="Vol. 2", number_of_pages=300))
    assert bad["volume_unverified"] is True
    assert mm.score_book(_doc(volume=None, page_count=900), _ol(number_of_pages=300))["volume_unverified"] is False


def test_label_volume_zh_and_subtitle_for_short_titles():
    doc = _doc(volume="3", candidates={"filename_title": [{"value": "虚构引论"}]})
    assert mm.merge_document(doc)["display_label"] == "虚构引论 第3卷"
    short = mm.merge_document(_doc(candidates={"filename_title": [{"value": "Calculus"}]}),
                              ol_record=_ol(title="Calculus", subtitle="Early Transcendentals"))
    assert short["display_label"] == "Calculus: Early Transcendentals"
    long = mm.merge_document(_doc(candidates={"filename_title": [{"value": "Synthetic Alpha"}]}),
                             ol_record=_ol(subtitle="More"))
    assert long["display_label"] == "Synthetic Alpha"


def test_ol_authors_dedup_staff_and_by_statement_longer_list():
    ol = _ol(authors=["Jane Doe", "jane doe", "Pearson Education Staff"], by_statement="by Jane Doe, John Roe and Ann Lee")
    f = mm.merge_document(_doc(), ol_record=ol)["fields"]
    assert f["authors"]["value"] == ["Jane Doe", "John Roe", "Ann Lee"] and f["authors"]["source"] == "openlibrary"
    f2 = mm.merge_document(_doc(candidates=_cands(filename_author=[{"value": "A One; B Two; C Three"}])),
                           ol_record=_ol(title="Operating Systems Three Easy Pieces", authors=["A One"]))["fields"]
    assert f2["authors"]["value"] == ["A One", "B Two", "C Three"] and f2["authors"]["source"] == "filename"


@pytest.mark.parametrize("text,n", [("Calculus 5/E", 5), ("Physics 2e", 2), ("Algebra 2nd Ed", 2),
                                    ("Algebra Second Edition", 2), ("algebra-third-edition", 3), ("线性代数 第四版修订", 4),
                                    ("Plain Title", None)])
def test_parse_edition_forms(text, n):
    assert mm.parse_edition(text) == n


def test_edition_taken_from_titles_and_raw_name_with_edition_num():
    f = mm.merge_document(_doc(candidates=_cands(pdf_title=[{"value": "Operating Systems 5/E", "confidence": "high"}])))["fields"]
    assert f["edition"]["source"] == "pdf_meta" and f["edition_num"]["value"] == 5
    f = mm.merge_document(_doc(raw_name="Some Book 3rd Ed.pdf"))["fields"]
    assert f["edition_num"]["value"] == 3 and f["edition_num"]["source"] == "filename"


def test_title_hygiene_tags_series_foreign_edition_and_publisher_dedupe():
    ol = _ol(title="<jats:p>Synthetic\n  Alpha</jats:p> (Wiley Series in Math)", publishers=["John Hopkins", "The Johns Hopkins University Press", "wiley"],
             subtitle=None)
    f = mm.merge_document(_doc(), ol_record=ol)["fields"]
    assert f["title"]["value"] == "Synthetic Alpha" and f["series_note"]["value"] == "Wiley Series in Math"
    assert "Series" in f["title"]["raw"]
    assert f["publisher"]["value"] == "The Johns Hopkins University Press; wiley"
    assert mm.split_series("Calculus - 10. edición") == ("Calculus", "10. edición")
    assert mm.split_series("Calculus (Intl. Edition)") == ("Calculus", "Intl. Edition")
    assert len(mm.clean_text("x" * 500)) == 200 and mm.clean_text("<b>a</b>\n b") == "a b"


def test_display_label_duplicates_disambiguated_by_edition_year_volume():
    def d(path, ed=None, year=None, vol=None):
        return {"source_path": path, "display_label": "Same Title",
                "fields": {"edition_num": {"value": ed}, "year": {"value": year}, "volume": {"value": vol}}}

    docs = [d("a", ed=2), d("b", ed=3), d("c", year=1999), d("e", year=2000), d("f"), d("g")]
    left = mm.disambiguate_labels(docs)
    labels = {x["source_path"]: x["display_label"] for x in docs}
    assert labels["a"] == "Same Title (2 ed.)" and labels["b"] == "Same Title (3 ed.)"
    assert left == [["c", "e", "f", "g"]] or sorted(left[0]) == ["c", "e", "f", "g"] or len(left) == 1


def test_language_field_and_year_int_and_stage_d_fields():
    cr = {"status": "hit", "title": "Synthetic Alpha", "issued_year": 2020, "language": "en", "type": "posted-content",
          "publisher": "bioRxiv", "article_number": "e1", "short_container_title": "J Syn", "container_title": "Journal",
          "authors": [{"family": "Doe", "given": "J"}]}
    f = mm.merge_document(_doc("paper", isbn_primary=None, doi_primary="10.1000/x.1"), cr_record=cr)["fields"]
    assert f["language"]["value"] == "en" and f["language"]["source"] == "crossref"
    assert f["article_number"]["value"] == "e1" and f["container_short"]["value"] == "J Syn"
    assert f["type"]["value"] == "posted-content" and f["preprint_server"]["value"] == "bioRxiv"
    z = mm.merge_document(_doc(candidates={"filename_title": [{"value": "概率论教程"}]}))["fields"]
    assert z["language"]["value"] == "zh"
    cip = {"title": "T", "authors": ["甲"], "translators": ["乙"], "year": "2019", "publisher": "P", "place": "北京",
           "edition": "3", "authors_et_al": True, "isbn": A}
    c = mm.merge_document(_doc(candidates={"cip": [cip], "filename_title": [{"value": "T"}]}))["fields"]
    assert c["year"]["value"] == 2019 and c["translators"]["value"] == ["乙"] and c["publish_place"]["value"] == "北京"
    assert c["authors_et_al"]["value"] is True and c["edition_num"]["value"] == 3


def test_ol_publish_places_and_cip_subtitle_rule():
    ol = _ol(publish_places=["Boston"], subtitle="Sub")
    f = mm.merge_document(_doc(), ol_record=ol)["fields"]
    assert f["publish_place"]["value"] == "Boston" and f["subtitle"]["value"] == "Sub"
    cip = {"title": "Synthetic Alpha", "authors": ["甲"], "isbn": A}
    f2 = mm.merge_document(_doc(candidates={"cip": [cip], "filename_title": [{"value": "Synthetic Alpha"}]}), ol_record=ol)["fields"]
    assert f2["subtitle"]["value"] is None


def test_records_for_uses_resolved_then_chain_and_papers_only_for_doi():
    class C:
        def get(self, kind, key):
            if key == "bad":
                raise ValueError
            return {"status": "hit", "k": key} if key in (B, "10.1000/x.1") else {"status": "miss"}

    doc = _doc(isbn_primary=A, isbn_alternates=[{"isbn": B}])
    assert mm.records_for(doc, None, C())[0]["k"] == B
    assert mm.records_for(doc, {"isbn": {"resolved": B}}, C())[0]["k"] == B
    assert mm.records_for(_doc(isbn_primary="bad"), None, C())[0] is None
    assert mm.records_for(_doc("paper", doi_primary="10.1000/x.1"), None, C())[1]["k"] == "10.1000/x.1"
    assert mm.records_for(_doc("book", doi_primary="10.1000/x.1"), None, C())[1] is None
    assert mm.records_for(_doc("note"), None, C()) == (None, None)


def test_overrides_keyed_by_sha_validated_and_typed():
    base = mm.merge_document(_doc(sha256="s1"))
    paper = mm.merge_document(_doc("paper", source_path="s/p.pdf", sha256="s2", isbn_primary=None))
    out, warn = mm.apply_overrides_checked([base, paper], {
        "s1": {"title": "T1", "isbn": "9787111000013", "bogus": 1, "accept": "yes"},
        "s/a.pdf": {"publisher": "Pub"},
        "s2": {"authors": "A One; B Two", "year": "2020", "volume": ""},
    })
    f = out[0]["fields"]
    assert f["title"]["value"] == "T1" and f["isbn"]["value"] == A and f["publisher"]["value"] == "Pub"
    assert warn == 2 and out[0]["review"] == base["review"]  # unknown field, non-true accept
    p = out[1]["fields"]
    assert p["authors"]["value"] == [{"name": "A One"}, {"name": "B Two"}] and p["year"]["value"] == 2020
    assert p["volume"]["value"] is None and p["volume"]["source"] == "user"
    out, warn = mm.apply_overrides_checked([base], {"s1": {"isbn": "9787111000014"}})
    assert warn == 1 and out[0]["fields"]["isbn"]["source"] != "user"


def _run2(script, args, capsys):
    path = ROOT / "scripts" / script
    old = sys.argv
    sys.argv = [str(path), *[str(a) for a in args]]
    try:
        try:
            runpy.run_path(str(path), run_name="__main__")
            code = 0
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old
    return code, capsys.readouterr()


def test_cli_multiple_override_files_later_wins_and_report_lists_duplicates(tmp_path, capsys):
    cand, res, cache = _inputs(tmp_path)
    data = json.loads(cand.read_text())
    data["documents"][0]["sha256"] = "sha-a"
    cand.write_text(json.dumps(data))
    o1, o2 = tmp_path / "o1.json", tmp_path / "o2.json"
    o1.write_text(json.dumps({"sha-a": {"title": "First", "publisher": "P1"}}))
    o2.write_text(json.dumps({"sha-a": {"title": "Second"}}))
    out = tmp_path / "o"
    code, _ = _run2("book_meta_merge.py", ["--candidates", cand, "--lookup-result", res, "--cache", cache, "--out", out,
                                           "--overrides", o1, "--overrides", o2], capsys)
    assert code == 0
    f = json.loads((out / "book_meta.json").read_text())["documents"][0]["fields"]
    assert f["title"]["value"] == "Second" and f["publisher"]["value"] == "P1"
    assert "剩余标签冲突组" in (out / "merge_report.md").read_text()


def _page_item(**kw):
    item = mm.merge_document(_doc(sha256="sha-x", volume="2", **kw), ol_record=_ol(number_of_pages=10))
    item["fields"]["subtitle"] = "not a dict"  # a malformed cell must not crash the page
    return item


def test_review_page_roundtrip_features(tmp_path, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("rp", ROOT / "scripts" / "book_meta_review_page.py")
    rp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rp)
    item = _page_item()
    item["fields"]["title"]["source"] = "user"
    html = rp.render_page([item])
    for needle in ('data-sha="sha-x"', 'data-user="1"', 'data-clear="volume"', 'data-clear="container_title"',
                   'data-field="subtitle"', 'data-field="edition"', "data-uselookup", "use lookup record"):
        assert needle in html, needle
    assert "volume_unverified" in html
    lk = rp.lookup_overrides({"lookup": {"openlibrary": {"title": "T", "authors": ["A"], "publishers": ["P"],
                                                          "publish_date": "May 1999", "edition_name": "2nd"}}})
    assert lk == {"title": "T", "authors": ["A"], "publisher": "P", "year": "1999", "edition": "2nd"}
    cr = rp.lookup_overrides({"lookup": {"crossref": {"title": "T", "authors": [{"family": "Doe", "given": "J"}], "issued_year": 2020}}})
    assert cr["authors"] == "J Doe" and cr["year"] == 2020
    assert "if (v === '') { return; }" in html and "clr.checked" in html


def test_review_server_serves_only_review_page_for_loopback_hosts(tmp_path):
    import http.client
    import importlib.util
    import threading
    from http.server import ThreadingHTTPServer

    spec = importlib.util.spec_from_file_location("rp2", ROOT / "scripts" / "book_meta_review_page.py")
    rp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rp)
    page = tmp_path / "review.html"
    page.write_text("<html>ok</html>")
    (tmp_path / "secret.txt").write_text("secret")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **k: None)  # port probe only
    port = srv.server_address[1]
    srv.server_close()
    srv = ThreadingHTTPServer(("127.0.0.1", port), rp.make_handler(page, port))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        def get(path, host):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", path, headers={"Host": host})
            r = c.getresponse()
            return r.status, r.read()

        assert get("/review.html", f"127.0.0.1:{port}") == (200, b"<html>ok</html>")
        assert get("/", f"localhost:{port}")[0] == 200
        assert get("/secret.txt", f"127.0.0.1:{port}")[0] == 404
        assert get("/review.html", "evil.example")[0] == 403
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------- anchors and title agreement


@pytest.mark.parametrize("text,expected", [
    ("Smith, John", ["Smith, John"]),
    ("Axler, Sheldon", ["Axler, Sheldon"]),
    ("Dahlman, Erik, Parkvall, Stefan, Sköld, Johan", ["Dahlman, Erik", "Parkvall, Stefan", "Sköld, Johan"]),
    ("Sadiku, Matthew N. O", ["Sadiku, Matthew N. O"]),
    ("By Axler, Sheldon?", ["Axler, Sheldon"]),
    ("Simplified (Bogatin, Eric)", ["Bogatin, Eric"]),
    ("Sartaj Sahni, Ellis Horowitz", ["Sartaj Sahni", "Ellis Horowitz"]),
    ("A One, B Two, C Three", ["A One", "B Two", "C Three"]),
    ("Smith, John; Doe, Jane", ["Smith, John", "Doe, Jane"]),
    ("Texas Instruments, Inc.", ["Texas Instruments Inc"]),
    ("Texas Instruments Incorporated", ["Texas Instruments Incorporated"]),
    ("任佳刚巫静", ["任佳刚巫静"]),
    ("Jane Doe (ed.)", ["Jane Doe"]),
    ("John Smith (University of X)", ["John Smith"]),
])
def test_split_authors_last_first_and_orgs(text, expected):
    assert mm.split_authors(text)[0] == expected


def test_last_first_names_still_match_by_surname():
    assert mm.author_match(["Smith, John"], ["John Smith"]) == 1.0
    assert mm.author_match(["Axler, Sheldon"], ["Sheldon Axler"]) == 1.0


@pytest.mark.parametrize("fn,raw", [
    ("SAMP4E", "SAMP4E.pdf"), ("PG999", "PG999.pdf"), ("ug999 7Series Transceivers", "ug999_7Series.pdf"),
    ("mspm0g9999-datasheet", "mspm0g9999-datasheet.pdf"), ("synth oop zh CN", "synth oop zh CN.pdf"),
])
def test_code_like_filename_never_anchors_so_pdf_title_wins(fn, raw):
    doc = _doc("book", raw_name=raw, candidates={"filename_title": [{"value": fn}],
                                                 "pdf_title": [{"value": "Synthetic Algebra Done Twice", "confidence": "high"}]})
    out = mm.merge_document(doc)
    assert out["fields"]["title"]["value"] == "Synthetic Algebra Done Twice" and "title_disagreement" not in out["review"]


def test_url_derived_filename_is_junk_anchor():
    doc = _doc("manual", raw_name="https www ti com lit ds x.pdf", candidates={
        "filename_title": [{"value": "https www ti com lit ds x"}], "pdf_title": [{"value": "SYNTH0 Datasheet Title", "confidence": "high"}]})
    assert mm.merge_document(doc)["fields"]["title"]["source"] == "pdf_meta"
    assert mm.is_junk_title("https://www.ti.com/lit/ds/x.pdf")


def test_manual_pdf_title_beats_filename_but_ocr_must_agree():
    base = {"filename_title": [{"value": "Zynq Reference"}]}
    pdf = mm.merge_document(_doc("manual", candidates={**base, "pdf_title": [{"value": "Entirely Different Words", "confidence": "high"}]}))
    assert pdf["fields"]["title"]["source"] == "pdf_meta" and pdf["review"] == ["no_bibliographic_source"][:0]
    ocr = mm.merge_document(_doc("manual", candidates={**base, "ocr_title": [{"value": "Entirely Different Words"}]}))
    assert ocr["fields"]["title"]["source"] == "filename"


def test_contest_header_is_junk_and_filename_kept():
    assert mm.is_junk_title("2019年全国大学生电子设计竞赛试题")
    assert mm.is_junk_title("第十二届竞赛试题")
    doc = _doc("other", candidates={"filename_title": [{"value": "虚构特性测试仪"}],
                                    "pdf_title": [{"value": "2019年全国大学生电子设计竞赛试题"}]})
    assert mm.merge_document(doc)["fields"]["title"]["value"] == "虚构特性测试仪"


def test_titles_agree_containment_and_subset():
    assert mm.titles_agree("Atkins' PHYSICAL CHEMISTRY", "Atkins' Physical Chemistry Peter Atkins Julio de Paula")
    assert mm.titles_agree("Algorithms", "Introduction to Algorithms") is True  # containment
    assert not mm.titles_agree("Chemistry", "Topology Notes")


def test_filename_title_leftovers_stripped():
    c = mm.clean_fn_title("Number Theory 4ed 2013 ISM by Jane Samplewood")
    assert c["title"] == "Number Theory" and c["authors"] == ["Jane Samplewood"]
    assert c["edition"] == 4 and c["year"] == 2013 and c["note"] == "ISM"
    assert mm.clean_fn_title("2020线性代数")["year"] is None
    f = mm.merge_document(_doc(candidates={"filename_title": [{"value": "Number Theory 4ed 2013 ISM by Jane Samplewood"}]}))["fields"]
    assert f["title"]["value"] == "Number Theory" and f["edition"]["value"] == "4" and f["year"]["value"] == 2013
    assert f["authors"]["value"] == ["Jane Samplewood"] and f["series_note"]["value"] == "ISM"


@pytest.mark.parametrize("ok", ["鲁迅全集", "Copyright Law", "Trademark Law and Practice", "Dot.com Bubble", "Email@Work"])
def test_junk_filter_does_not_overmatch(ok):
    assert not mm.is_junk_title(ok), ok


@pytest.mark.parametrize("junk", ["全集", "© 2020 Foo", "all rights reserved", "mail me at a.b@x.org", "套装"])
def test_junk_filter_still_catches_anchored_patterns(junk):
    assert mm.is_junk_title(junk), junk


def test_year_override_extracts_four_digits_or_warns():
    doc = mm.merge_document(_doc(sha256="y1"))
    out, w = mm.apply_overrides_checked([doc], {"y1": {"year": "2013年"}})
    assert out[0]["fields"]["year"]["value"] == 2013 and w == 0
    out, w = mm.apply_overrides_checked([doc], {"y1": {"year": "abcd"}})
    assert out[0]["fields"]["year"]["source"] != "user" and w == 1
    assert mm._year_from_text("1399") is None and mm._year_from_text("c.1400") == 1400 and mm._year_from_text("2101") is None


def test_isbn_can_be_cleared_by_override():
    doc = mm.merge_document(_doc(sha256="i1", candidates={"filename_title": [{"value": "T"}],
                                                          "isbn": [{"value": A, "source": "text_layer", "confidence": "high"}]}))
    assert doc["fields"]["isbn"]["value"] == A
    for blank in ("", None):
        out, w = mm.apply_overrides_checked([doc], {"i1": {"isbn": blank}})
        assert out[0]["fields"]["isbn"] == {"value": None, "source": "user", "confidence": "high"} and w == 0


def test_override_rebuilds_label_and_edition_num():
    doc = mm.merge_document(_doc(sha256="e1", volume="2", candidates={"filename_title": [{"value": "Calculus"}]}))
    assert doc["display_label"] == "Calculus, Vol. 2"
    out, _ = mm.apply_overrides_checked([doc], {"e1": {"subtitle": "Early Transcendentals", "edition": "第5版"}})
    assert out[0]["display_label"] == "Calculus: Early Transcendentals, Vol. 2"
    assert out[0]["fields"]["edition_num"]["value"] == 5
    out, _ = mm.apply_overrides_checked([doc], {"e1": {"volume": "3"}})
    assert out[0]["display_label"] == "Calculus, Vol. 3"
    note = mm.merge_document(_doc("note", sha256="n1"))
    out, _ = mm.apply_overrides_checked([note], {"n1": {"title": "Renamed"}})
    assert out[0]["display_label"] == "Renamed（笔记）"


def test_volume_suffix_skipped_when_title_has_marker():
    for title in ("Algebra (Volume 3)", "Algebra Volume III", "虚构引论 第3卷", "Algebra Vol. 3", "代数 下册"):
        vol = "3"
        d = _doc(volume=vol, candidates={"filename_title": [{"value": title}]})
        assert mm.merge_document(d)["display_label"] == title, title
    assert mm.merge_document(_doc(volume="2", candidates={"filename_title": [{"value": "Algebra Volume 3"}]}))["display_label"] == "Algebra Volume 3, Vol. 2"


def test_duplicate_groups_split_into_same_id_files_and_collisions():
    def d(path, label, doi=None, isbn=None, sha=None):
        return {"source_path": path, "display_label": label, "sha256": sha,
                "fields": {"doi": {"value": doi}, "isbn": {"value": isbn}}}

    docs = [d("a", "X", doi="10.1/a"), d("b", "X", doi="10.1/A"), d("c", "Y", isbn=A), d("e", "Y", isbn=B),
            d("f", "Z", sha="s"), d("g", "Z", sha="s")]
    left = [["a", "b"], ["c", "e"], ["f", "g"]]
    same, coll = mm.classify_duplicate_groups(docs, left)
    assert same == [["a", "b"], ["f", "g"]] and coll == [["c", "e"]]


def test_review_page_year_validation_and_clear_in_script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("rp3", ROOT / "scripts" / "book_meta_review_page.py")
    rp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rp)
    html = rp.render_page([])
    assert "1[4-9]" in html and "20\\d\\d|2100" in html and "year ignored" in html and 'id="warn"' in html


def test_doc_numbers_and_single_letters_are_not_authors():
    assert mm.split_authors("Texas Instruments Incorporated;ZHCZ042, F")[0] == ["Texas Instruments Incorporated"]
    assert mm.split_authors("SLASEX6, C; Jane Doe")[0] == ["Jane Doe"]


# ---------------------------------------------------------------- conflicts and numbered headings


def _other(fn, pdf=None, ocr=None, kind="other", raw=None, **extra):
    c = {"filename_title": [{"value": fn}]}
    if pdf:
        c["pdf_title"] = [{"value": pdf, "confidence": "high"}]
    if ocr:
        c["ocr_title"] = [{"value": ocr, "confidence": "low"}]
    c.update(extra)
    return _doc(kind, raw_name=raw or fn + ".pdf", candidates=c)


def test_other_pdf_title_must_agree_with_filename_manual_keeps_pdf_win():
    stale = mm.merge_document(_other("2015-E 10MHz-20MHz虚构仪", pdf="虚构绘图板"))
    assert stale["fields"]["title"]["source"] == "filename" and stale["review"] == []
    man = mm.merge_document(_other("Zynq Board Manual", pdf="Entirely Different Words", kind="manual"))
    assert man["fields"]["title"]["source"] == "pdf_meta"
    ok = mm.merge_document(_other("Synthetic Syllabus Outline", pdf="Synthetic Syllabus Outline Extra"))
    assert ok["fields"]["title"]["source"] == "pdf_meta"


def test_year_conflict_is_disagreement_and_contest_names_are_not_code_like():
    doc = _other("虚构科技大学2026年硕士研究生招生考试初试自命题科目考试大纲",
                 pdf="虚构科技大学2020年硕士研究生招生考试初试自命题科目考试大纲",
                 ocr="虚构科技大学2026年硕士研究生招")
    f = mm.merge_document(doc)["fields"]["title"]
    assert f["source"] == "filename" and "2026" in f["value"]
    code, url = mm._filename_flags({"raw_name": "2015-E_10MHz-20MHz虚构仪.pdf"}, "2015-E 10MHz-20MHz虚构仪")
    assert code is False and url is False
    assert mm._filename_flags({}, "ug999 7Series")[0] is True


@pytest.mark.parametrize("junk", ["0.1 Reference Documents", "1.2 Scope of this guide", "第一节 概述", "3. Overview of Things"])
def test_numbered_headings_are_junk(junk):
    assert mm.is_junk_title(junk)


def test_single_caps_vendor_title_is_junk_and_company_stems():
    doc = _other("XX-BOARD100-F V1.0 开发板用户手册", pdf="RIGUKE", kind="manual")
    assert mm.merge_document(doc)["fields"]["title"]["source"] == "filename"
    doc2 = _other("Some Board Guide", pdf="ACMEWARE", kind="manual", pdf_author=[{"value": "Acmeware Ltd"}])
    assert mm.merge_document(doc2)["fields"]["title"]["source"] == "filename"
    assert mm._vendor_junk({}, "RIGUKE") and not mm._vendor_junk({}, "UNIX")


def test_url_derived_filename_uses_last_meaningful_segment():
    assert mm.url_title("https software dl ti com msp430 esd mspm0 sdk 2") == "mspm0 sdk 2"
    assert mm.url_title("https www example com") == "https www example com"
    doc = _other("https software dl ti com msp430 esd mspm0 sdk 2", kind="manual")
    assert mm.merge_document(doc)["fields"]["title"]["value"] == "mspm0 sdk 2"


def test_manual_other_pdf_author_junk_dropped():
    for raw in ("Provided By ALLDATASHEET.COM(FREE DATASHEET DOWNLOAD SITE)", "\\376\\377\\000K\\000T", "Windows User",
                "mtzhao", "NUEDC", "FUJUN"):
        doc = _other("Board Guide", kind="manual", pdf_author=[{"value": raw}])
        assert mm.merge_document(doc)["fields"]["authors"]["value"] is None, raw
    ok = mm.merge_document(_other("Board Guide", kind="manual", pdf_author=[{"value": "Qiongzhi Wu"}]))
    assert ok["fields"]["authors"]["value"] == ["Qiongzhi Wu"]
    vend = mm.merge_document(_other("Board Guide", kind="manual", pdf_author=[{"value": "TI"}], vendor=[{"value": "TI"}]))
    assert vend["fields"]["authors"]["value"] == ["TI"]
    book = mm.merge_document(_other("Board Guide", kind="book", pdf_author=[{"value": "mtzhao"}]))
    assert book["fields"]["authors"]["value"] == ["mtzhao"]  # only manual/other are filtered


def test_ol_authors_role_phrases_dedup_and_fused_names():
    names, trans = mm.clean_ol_authors(["V. I. Arnold. Translated", "edited by Richard A. Silverman"])
    assert names == ["V. I. Arnold"] and trans == []
    names, trans = mm.clean_ol_authors(["Jane Doe", "Translated by Pierre Roe", "John Smith, ed."])
    assert names == ["Jane Doe", "John Smith"] and trans == ["Pierre Roe"]
    lay = ["David C. Lay", "Lay", "Davic C. Lay", "Steven R. Lay", "Judi J. McDonald", "David Lay", "Judi McDonald",
           "David C. Lay; Steven R. Lay; Judi J. McDonald", "Judi McDonald David Lay", "Steven Lay"]
    assert mm.clean_ol_authors(lay)[0] == ["David C. Lay", "Steven R. Lay", "Judi J. McDonald"]
    assert mm.clean_ol_authors(["Smith", "John Smith"])[0] == ["John Smith"]
    ol = _ol(authors=["V. I. Arnold. Translated"], by_statement="by V.I. Arnold. Translated and edited by Richard A. Silverman")
    f = mm.merge_document(_doc(), ol_record=ol)["fields"]
    assert f["authors"]["value"] == ["V. I. Arnold"] or f["authors"]["value"] == ["V.I. Arnold"]


def test_initial_periods_kept():
    assert mm.split_authors("Smith, J.")[0] == ["Smith, J."]
    assert mm.split_authors("Bishop, Christopher M.")[0] == ["Bishop, Christopher M."]
    assert mm.split_authors("Jane Q. Doe.")[0] == ["Jane Q. Doe"] or mm.split_authors("Jane Q. Doe.")[0] == ["Jane Q. Doe."]
    assert mm.split_authors("A One, B Two etc.")[0] == ["A One", "B Two"]


def test_allcaps_titles_use_filename_casing_else_title_case():
    d = _other("Atkins’ Physical Chemistry", ocr="Atkins' PHYSICAL CHEMISTRY", kind="book")
    assert mm.merge_document(d)["fields"]["title"] == {"value": "Atkins’ Physical Chemistry", "source": "ocr", "confidence": "low"}
    assert mm._fix_caps("POINTERS ON C", "Pointers on C") == "Pointers on C"
    assert mm._fix_caps("OPERATING SYSTEMS FOR DSP", "") == "Operating Systems FOR DSP"
    assert mm._fix_caps("UNIX Network Programming", "") == "UNIX Network Programming"
    assert mm._fix_caps("C and OS", "") == "C and OS"
    assert mm._fix_caps("ORGANIC CHEMISTRY", "Totally Other") == "Organic Chemistry"


def test_ocr_fragment_of_filename_title_loses():
    d = _other("Introduction to Algorithms", ocr="ALGORITHMS", kind="book")
    f = mm.merge_document(d)["fields"]["title"]
    assert f["value"] == "Introduction to Algorithms" and f["source"] == "filename"
    assert mm._is_fragment("Linear Algebra", "Linear Algebra and Its Applications")
    assert not mm._is_fragment("Network Science", "Network Science")


# ---------------------------------------------------------------- edition tokens


@pytest.mark.parametrize("fn,title,ed", [
    ("Synthetic Alpha Guide 2nd Edition", "Synthetic Alpha Guide", 2),
    ("Synthetic Alpha Guide, Second Edition", "Synthetic Alpha Guide", 2),
    ("Synthetic Alpha Guide 5/E", "Synthetic Alpha Guide", 5),
    ("Synthetic Alpha Guide 3e", "Synthetic Alpha Guide", 3),
    ("Synthetic Alpha Guide 4ed", "Synthetic Alpha Guide", 4),
    ("合成数据库（第10版）", "合成数据库", 10),
    ("Synthetic Alpha Guide (3rd ed.)", "Synthetic Alpha Guide", 3),
])
def test_clean_fn_title_strips_edition_tokens(fn, title, ed):
    c = mm.clean_fn_title(fn)
    assert c["title"] == title and c["edition"] == ed


def test_ocr_title_kept_when_filename_differs_only_by_edition_year_or_series():
    for fn in ("Synthetic Alpha Guide 2nd Edition", "Synthetic Alpha Guide 2013", "Synthetic Alpha Guide ISM"):
        d = _other(fn, ocr="Synthetic Alpha Guide", kind="book", raw=fn + ".pdf")
        out = mm.merge_document(d)
        assert out["fields"]["title"]["value"] == "Synthetic Alpha Guide" and out["fields"]["title"]["source"] == "ocr", fn
        assert "title_disagreement" not in out["review"]
    d = _other("Synthetic Alpha Guide 2nd Edition", ocr="SYNTHETIC ALPHA GUIDE", kind="book")
    out = mm.merge_document(d)
    assert out["fields"]["edition_num"]["value"] == 2
    assert out["fields"]["title"]["value"] == "Synthetic Alpha Guide"
    assert not mm._is_fragment("Synthetic Alpha Guide", "Synthetic Alpha Guide 2nd Edition")
    assert not mm._is_fragment("Synthetic Alpha Guide", "Synthetic Alpha Guide (2013)")


def test_fragment_still_loses_and_filename_title_never_keeps_edition_token():
    assert mm._is_fragment("ALGORITHMS", "Introduction to Algorithms 3rd Edition")
    d = _other("Introduction to Algorithms 3rd Edition", ocr="ALGORITHMS", kind="book")
    f = mm.merge_document(d)["fields"]
    assert f["title"]["value"] == "Introduction to Algorithms" and f["title"]["source"] == "filename"
    assert f["edition_num"]["value"] == 3
    d2 = _other("Plain Filename Title 2e", kind="book")
    f2 = mm.merge_document(d2)["fields"]
    assert f2["title"]["value"] == "Plain Filename Title" and f2["edition_num"]["value"] == 2


def test_display_label_volume_suffix_follows_title_script():
    def d(path, label, vol):
        return {"source_path": path, "display_label": label,
                "fields": {"edition_num": {"value": None}, "year": {"value": None}, "volume": {"value": vol}}}

    docs = [d("a", "数学分析", "上"), d("b", "数学分析", "2"), d("c", "Analysis", "1"), d("d", "Analysis", "2")]
    mm.disambiguate_labels(docs)
    labels = {x["source_path"]: x["display_label"] for x in docs}
    assert labels == {"a": "数学分析 上册", "b": "数学分析 第2卷", "c": "Analysis (Vol. 1)", "d": "Analysis (Vol. 2)"}
