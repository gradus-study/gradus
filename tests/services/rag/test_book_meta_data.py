"""BOOK-META-DATA own tests (non-gate): label for half volumes, place helpers, filename-position order,
CIP place, wire_bib carry, override display."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from deeptutor.services.rag import book_meta as bm
from deeptutor.services.rag import book_meta_merge as bmm
from deeptutor.services.rag import book_meta_publish as bmp


def _doc(title, *, volume=None, raw_name=None, path="synthetic/own.pdf", isbn="9787111000013"):
    return {
        "source_path": path, "kb": "k", "kind": "book", "volume": volume, "isbn_primary": isbn,
        "raw_name": raw_name, "review": [],
        "candidates": {"filename_title": [{"value": title, "source": "filename", "confidence": "medium"}],
                       "isbn": [{"value": isbn, "source": "text_layer", "confidence": "high"}]},
    }


def _ol(title, authors, **kw):
    r = {"status": "hit", "title": title, "subtitle": None, "authors": authors, "publishers": ["P"],
         "publish_places": [], "publish_date": "2015", "edition_name": None, "by_statement": None,
         "isbn_13": ["9787111000013"], "isbn_mismatch": False}
    r.update(kw)
    return r


def test_half_volume_label_zh():
    for half in ("上", "中", "下"):
        out = bmm.merge_document(_doc("高等数学", volume=half))
        assert out["display_label"] == f"高等数学 {half}册"
    assert bmm.merge_document(_doc("高等数学", volume="2"))["display_label"] == "高等数学 第2卷"
    assert bmm.merge_document(_doc("高等数学 上册", volume="上"))["display_label"] == "高等数学 上册"
    assert bmm.merge_document(_doc("Calculus", volume="2"))["display_label"] == "Calculus, Vol. 2"


def test_normalize_place():
    n = bmm.normalize_place
    assert n("Cambridge; New York") == "Cambridge"
    assert n("Upper Saddle River, N.J") == "Upper Saddle River, N.J."
    assert n("[London]") == "London"
    assert n("Ottawa, Ont") == "Ottawa, Ont"
    assert n("Princeton, NJ") == "Princeton, NJ"
    assert n("  ") is None and n(None) is None
    assert n(n("Hoboken / NJ")) == n("Hoboken / NJ")


def test_filename_position_order_when_no_author_candidate():
    doc = _doc("Synthetic circuits", raw_name="James_W._Sampleson_Susan_Riedler_Synthetic_Circuits.pdf")
    out = bmm.merge_document(doc, ol_record=_ol("Synthetic circuits", ["Susan Riedler", "James William Sampleson"]))
    assert out["match"]["decision"] == "accept"
    assert out["fields"]["authors"]["value"] == ["James William Sampleson", "Susan Riedler"]
    # idempotent
    assert bmm.merge_document(doc, ol_record=_ol("Synthetic circuits", ["James William Sampleson", "Susan Riedler"]))[
        "fields"]["authors"]["value"] == ["James William Sampleson", "Susan Riedler"]


def test_edition_from_ol_title_marker():
    out = bmm.merge_document(_doc("Synthetic circuits", raw_name="Synthetic circuits 10th ed.pdf"),
                             ol_record=_ol("Synthetic circuits - 10. edición", ["Ada Synthetic"]))
    assert out["fields"]["edition_num"]["value"] == 10


def test_zh_place_never_from_ol_and_publish_place_override_display():
    out = bmm.merge_document(_doc("高等数学"), ol_record=_ol("高等数学", ["张三"], publish_places=["Beijing"]))
    assert out["fields"]["publish_place"]["value"] is None
    docs, warn = bmm.apply_overrides_checked([out], {out["source_path"]: {"publish_place": "[北京; 上海]"}})
    assert warn == 0
    assert docs[0]["fields"]["publish_place"]["value"] == "北京"
    assert docs[0]["fields"]["publish_place_display"]["value"] == "北京"


def test_parse_cip_keeps_place():
    text = "图书在版编目(CIP)数据\n高等数学 / 张三著. -- 北京：高等教育出版社, 2019.\nISBN 978-7-04-000001-9"
    cip = bm.parse_cip(text)
    assert cip is not None and cip["place"] == "北京"
    assert cip["publisher"] == "高等教育出版社" and cip["year"] == "2019"


def test_wire_bib_carries_volume_and_display_place():
    bib = {"title": "T", "volume": "2", "publish_place": "Cambridge", "publish_place_display": "Cambridge",
           "sources": {"x": "y"}}
    out = bmp.wire_bib(bib)
    assert out["volume"] == "2" and out["publish_place_display"] == "Cambridge" and "sources" not in out


def test_authors_override_cleaned_for_zh_book():
    out = bmm.merge_document(_doc("虚构引论"))
    docs, warn = bmm.apply_overrides_checked([out], {out["source_path"]: {"authors": ["A. I. 虚构斯基"]}})
    assert warn == 0 and docs[0]["fields"]["authors"]["value"] == ["虚构斯基"]
    en = bmm.merge_document(_doc("Algebra"))
    docs, _ = bmm.apply_overrides_checked([en], {en["source_path"]: {"authors": ["A. I. 虚构斯基"]}})
    assert docs[0]["fields"]["authors"]["value"] == ["A. I. 虚构斯基"]


def test_place_brackets_inner_kept_and_sine_loco_dropped():
    n = bmm.normalize_place
    assert n("New York (N.Y.)") == "New York (N.Y.)"
    assert n("Cambridge [England]") == "Cambridge [England]"
    assert n("Cambridge [Mass.]") == "Cambridge [Mass.]"
    assert n("[Cambridge]") == "Cambridge" and n("[Cambridge") == "Cambridge" and n("（北京）") == "北京"
    for raw in ("[S.l.]", "S.l.", "s.l.", "[Place of publication not identified]",
                "Place of publication not identified", "[出版地不详]", "出版地不详"):
        assert n(raw) is None, raw


def test_edition_gap_never_from_bare_digits():
    ol = _ol("1984", ["Ada Synthetic"])
    out = bmm.merge_document(_doc("1984"), ol_record=ol)
    assert out["fields"]["edition_num"]["value"] is None
    out = bmm.merge_document(_doc("Calculus"), ol_record=_ol("Calculus", ["Ada Synthetic"], subtitle="37"))
    assert out["fields"]["edition_num"]["value"] is None


def test_edition_from_ol_title_needs_isbn_in_record_and_foreign_needs_evidence():
    # English marker in OL subtitle with the ISBN in the record: taken, source and confidence from OL
    out = bmm.merge_document(_doc("Calculus"), ol_record=_ol("Calculus", ["Ada Synthetic"], subtitle="Tenth Edition"))
    assert out["fields"]["edition_num"]["value"] == 10 and out["fields"]["edition_num"]["source"] == "openlibrary"
    # foreign marker without support in file name / metadata: no edition
    out = bmm.merge_document(_doc("Synthetic circuits"),
                             ol_record=_ol("Synthetic circuits - 10. edición", ["Ada Synthetic"]))
    assert out["fields"]["edition_num"]["value"] is None
    # same number shown by the file name: taken
    out = bmm.merge_document(_doc("Synthetic circuits", raw_name="Synthetic circuits 10th edition.pdf"),
                             ol_record=_ol("Synthetic circuits - 10. edición", ["Ada Synthetic"]))
    assert out["fields"]["edition_num"]["value"] == 10
    # record without our ISBN: its title marker is not used
    out = bmm.merge_document(_doc("Calculus"), ol_record=_ol("Calculus", ["Ada Synthetic"], subtitle="Tenth Edition",
                                                           isbn_mismatch=True))
    assert out["fields"]["edition_num"]["value"] is None


def test_zh_author_nationality_prefix():
    assert bmm.clean_zh_author("（美）A. 尼尔森") == "尼尔森"
    assert bmm.clean_zh_author("(美) A. 尼尔森") == "尼尔森"
    assert bmm.clean_zh_author("【英】尼尔森") == "【英】尼尔森"  # no Latin: untouched
    assert bmm.clean_zh_author("A. I. 虚构斯基") == "虚构斯基"


def test_surname_position_fallback_guards():
    ol = _ol("Road", ["Ada Long", "Bob Smith"])
    doc = _doc("Road", raw_name="Smith on the Long road.pdf")
    out = bmm.merge_document(doc, ol_record=ol)
    assert out["match"]["decision"] == "accept"
    assert out["fields"]["authors"]["value"] == ["Ada Long", "Bob Smith"]
    doc = _doc("Road", raw_name="Bob_Smith_Ada_Long_Road.pdf")
    assert bmm.merge_document(doc, ol_record=ol)["fields"]["authors"]["value"] == ["Bob Smith", "Ada Long"]
    doc = _doc("Road", raw_name="Smith Smith Long Road.pdf")  # repeated surname: keep Open Library order
    assert bmm.merge_document(doc, ol_record=ol)["fields"]["authors"]["value"] == ["Ada Long", "Bob Smith"]
    doc = _doc("Synthetic circuits", raw_name="James_W._Sampleson_Susan_Riedler_Synthetic_Circuits_RL-2015Book4You.pdf")
    out = bmm.merge_document(doc, ol_record=_ol("Synthetic circuits", ["Susan Riedler", "James William Sampleson"]))
    assert out["fields"]["authors"]["value"] == ["James William Sampleson", "Susan Riedler"]
