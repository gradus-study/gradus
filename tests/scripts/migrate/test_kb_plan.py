"""Library plan builder: mapping matcher, source rules, naming, metadata (synthetic data)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.migrate import kb_plan
from scripts.migrate.kb_plan import MappingError, build_plan

from .conftest import inventory, mapping, owui, row, staging, write



def _plan(tmp_path, rows, *, files=None, **mapping_changes):
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    return build_plan(
        inventory(tmp_path, rows), staging(tmp_path, files), src, mapping(tmp_path, **mapping_changes), None
    )


def test_match_by_file_id_and_by_filename_both_work(tmp_path):
    src = tmp_path / "src"
    owui(src, "f1", "a.md", "SYNTH a\n")
    owui(src, "f2", "b.md", "SYNTH b\n")
    rows = [row("KB-1", "a.md", "f1", ".md"), row("KB-1", "b.md", "f2", ".md")]
    plan = _plan(
        tmp_path,
        rows,
        exclude=[
            {"match": {"file_id": "f1", "filename": "ignored-readability-name.md"}, "reason": "by id"},
            {"match": {"filename": "b.md"}, "reason": "by name"},
        ],
    )
    assert {e["file_id"]: e["reason"] for e in plan["excluded"]} == {"f1": "by id", "f2": "by name"}


@pytest.mark.parametrize(
    "match",
    [{"filename": "nope.md"}, {"file_id": "missing-id"}, {"filename": "dup.md"}, {}],
    ids=["filename-zero", "file_id-zero", "filename-many", "empty"],
)
def test_match_that_is_not_exactly_one_row_is_an_error(tmp_path, match):
    rows = [row("KB-1", "dup.md", "f1", ".md"), row("KB-1", "dup.md", "f2", ".md")]
    with pytest.raises(MappingError):
        _plan(tmp_path, rows, exclude=[{"match": match, "reason": "x"}])


def test_unknown_target_kb_is_an_error(tmp_path):
    rows = [row("KB-1", "a.md", "f1", ".md")]
    with pytest.raises(MappingError):
        _plan(tmp_path, rows, overrides=[{"match": {"file_id": "f1"}, "kb": "tm_nowhere"}])


def test_exclude_beats_override_and_unsupported_suffix_is_excluded(tmp_path):
    rows = [row("KB-1", "a.md", "f1", ".md"), row("KB-204", "tree.json", "f2", ".json", "NON_PDF")]
    plan = _plan(
        tmp_path,
        rows,
        overrides=[{"match": {"file_id": "f1"}, "kb": "kb_manuals"}],
        exclude=[{"match": {"file_id": "f1"}, "reason": "mapped out"}],
    )
    reasons = {e["file_id"]: e["reason"] for e in plan["excluded"]}
    assert reasons["f1"] == "mapped out"
    assert ".json" in reasons["f2"]
    assert plan["kbs"] == {} and plan["unresolved"] == []


def test_row_without_target_kb_is_unresolved(tmp_path):
    plan = _plan(tmp_path, [row("KB-777 other", "a.md", "f1", ".md")])
    assert [u["file_id"] for u in plan["unresolved"]] == ["f1"]
    assert "KB-777" in plan["unresolved"][0]["reason"]


def test_staged_entry_missing_on_disk_is_unresolved(tmp_path):
    files = {"f1": {"staged_path": "staged/local_pdf/gone.pdf", "sha256": "ab" * 32}}
    plan = _plan(tmp_path, [row("KB-1", "a.md", "f1", ".md")], files=files)
    assert [u["file_id"] for u in plan["unresolved"]] == ["f1"]
    assert "gone.pdf" in plan["unresolved"][0]["reason"]


def test_pdf_txt_row_with_staged_pdf_gets_single_pdf_suffix(tmp_path):
    write(tmp_path / "src/staged/downloads/x.pdf", b"%PDF synthetic")
    files = {"f1": {"staged_path": "staged/downloads/x.pdf", "sha256": "cd" * 32}}
    plan = _plan(tmp_path, [row("KB-2", "考试大纲.pdf.txt", "f1", ".txt", "DOWNLOADS")], files=files)
    assert [d["raw_name"] for d in plan["kbs"]["kb_manuals"]["documents"]] == ["考试大纲.pdf"]


def test_extensionless_row_uses_whole_name_with_pdf_suffix(tmp_path):
    write(tmp_path / "src/staged/mineru_origin/n.pdf", b"%PDF synthetic")
    files = {"f1": {"staged_path": "staged/mineru_origin/n.pdf", "sha256": "ef" * 32}}
    plan = _plan(tmp_path, [row("KB-1", "A friendly intro v3.1", "f1", "", "MINERU_ORIGIN_PDF")], files=files)
    assert [d["raw_name"] for d in plan["kbs"]["kb_textbooks"]["documents"]] == ["A friendly intro v3.1.pdf"]


def test_metadata_tags_source_kind_and_discipline(tmp_path):
    src = tmp_path / "src"
    owui(src, "n1", "note.md", "SYNTH note\n")
    owui(src, "s1", "syllabus.docx.txt", "SYNTH syllabus\n")
    owui(src, "m1", "man.md", "SYNTH manual\n")
    rows = [
        row("KB-201 医学笔记", "note.md", "n1", ".md"),
        row("KB-201 医学笔记", "syllabus.docx.txt", "s1", ".txt"),
        row("KB-2", "man.md", "m1", ".md"),
    ]
    plan = _plan(
        tmp_path,
        rows,
        overrides=[{"match": {"file_id": "s1"}, "kb": "kb_curriculum", "tags": ["大纲"], "discipline": "medicine"}],
    )
    note = plan["kbs"]["kb_textbooks"]["documents"][0]
    assert (note["tags"], note["source_kind"], note["discipline"]) == (["笔记"], "note", "medicine")
    assert plan["kbs"]["kb_textbooks"]["tag_weights"] == {"笔记": 0.7}
    syllabus = plan["kbs"]["kb_curriculum"]["documents"][0]
    assert syllabus["raw_name"] == "syllabus.docx.txt"
    assert syllabus["source_kind"] == "syllabus" and "笔记" in syllabus["tags"] and "大纲" in syllabus["tags"]
    manual = plan["kbs"]["kb_manuals"]["documents"][0]
    assert (manual["tags"], manual["source_kind"]) == (["手册"], "manual")
    assert note["upload_refs"] == [{"kb": "KB-201", "file_id": "n1", "filename": "note.md"}]


def test_plan_lists_only_kbs_with_documents_and_md_has_counts(tmp_path):
    src = tmp_path / "src"
    owui(src, "f1", "a.md", "SYNTH a\n")
    out = tmp_path / "out" / "kb_plan.json"
    plan = build_plan(
        inventory(tmp_path, [row("KB-1", "a.md", "f1", ".md")]),
        staging(tmp_path),
        src,
        mapping(tmp_path),
        out,
    )
    assert list(plan["kbs"]) == ["kb_textbooks"]
    assert json.loads(out.read_text(encoding="utf-8")) == plan
    md = (out.parent / "kb_plan.md").read_text(encoding="utf-8")
    assert "`kb_textbooks`" in md and "Total documents: 1" in md


def test_command_line_requires_the_mapping(tmp_path, capsys):
    args = ["--inventory", "inv.json", "--staging-map", "map.json", "--source-root", str(tmp_path), "--out", "plan.json"]
    with pytest.raises(SystemExit) as exc:
        kb_plan.main(args)
    assert exc.value.code == 2 and "--mapping" in capsys.readouterr().err


# ---------------------------------------------------------------- staging map, naming, translations

from .conftest import paper_pdf, sha  # noqa: E402


def _staged(tmp_path, name, data):
    write(tmp_path / "src" / "staged" / "local_pdf" / name, data)
    return {"staged_path": f"staged/local_pdf/{name}", "sha256": sha(data)}


def _lit_mapping(**changes):
    return {"owui_kb_targets": {"KB-204": "kb_papers_a"}, "discipline_by_owui_kb": {"KB-204": "medicine"}, **changes}


def _lit_plan(tmp_path, papers):
    """papers: [(file_id, filename, pdf bytes)] staged into KB-204 (kb_papers_a)."""
    files, rows = {}, []
    for file_id, filename, data in papers:
        files[file_id] = _staged(tmp_path, f"{file_id}.pdf", data)
        rows.append(row("KB-204", filename, file_id, ".pdf", "UPLOAD_ORIGINAL_PROD_ONLY"))
    return _plan(tmp_path, rows, files=files, **_lit_mapping())


def test_missing_or_wrong_staging_map_is_an_error(tmp_path):
    (tmp_path / "src").mkdir()
    inv = inventory(tmp_path, [row("KB-1", "a.md", "f1", ".md")])
    with pytest.raises(kb_plan.StagingMapError):
        build_plan(inv, tmp_path / "nope.json", tmp_path / "src", mapping(tmp_path), None)
    bad = write(tmp_path / "bad.json", json.dumps({"schema": "something_else", "files": {}}))
    with pytest.raises(kb_plan.StagingMapError):
        build_plan(inv, bad, tmp_path / "src", mapping(tmp_path), None)


def test_rows_sharing_one_staged_pdf_are_named_after_the_pdf(tmp_path):
    data = paper_pdf("SYNTH shared manual", pages=1, nonce="m")
    entry = _staged(tmp_path, "matlab_ref.pdf", data)
    rows = [row("KB-2", f"matlab_ref-{i}.md", f"f{i}", ".md", "LOCAL_PDF") for i in (1, 2, 3)]
    plan = _plan(tmp_path, rows, files={f"f{i}": entry for i in (1, 2, 3)})
    docs = plan["kbs"]["kb_manuals"]["documents"]
    assert [d["raw_name"] for d in docs] == ["matlab_ref.pdf"]
    assert len(docs[0]["upload_refs"]) == 3
    assert plan["merge_conflicts"] == []


def test_merge_conflicts_are_listed_and_source_kind_precedence_applies(tmp_path):
    src = tmp_path / "src"
    owui(src, "n1", "same.md", "SYNTH identical body\n")
    owui(src, "n2", "same.md", "SYNTH identical body\n")
    rows = [row("KB-201 笔记", "same.md", "n1", ".md"), row("KB-1", "same.md", "n2", ".md")]
    plan = _plan(tmp_path, rows, owui_kb_targets={"KB-1": "kb_textbooks", "KB-201": "kb_textbooks"})
    (doc,) = plan["kbs"]["kb_textbooks"]["documents"]
    assert doc["source_kind"] == "note" and doc["tags"] == ["笔记"] and doc["discipline"] in {"electronics", "medicine"}
    assert {c["field"] for c in plan["merge_conflicts"]} == {"tags", "discipline", "source_kind"}
    assert all(c["kb"] == "kb_textbooks" and c["raw_name"] == "same.md" for c in plan["merge_conflicts"])
    out = tmp_path / "o" / "kb_plan.json"
    build_plan(inventory(tmp_path, rows), staging(tmp_path), src, mapping(tmp_path, owui_kb_targets={"KB-1": "kb_textbooks", "KB-201": "kb_textbooks"}), out)
    assert "Merge conflicts (3)" in (out.parent / "kb_plan.md").read_text(encoding="utf-8")


def test_compare_translation_is_excluded_and_original_kept(tmp_path):
    lead = "SYNTH Glioma resection outcomes in a cohort study of adult patients treated at one centre"
    original = paper_pdf(lead, pages=4, nonce="en")
    translated = paper_pdf(lead, pages=4, cjk=True, nonce="zh")
    plan = _lit_plan(tmp_path, [("o1", "paper.pdf", original), ("t1", "paper.compare.pdf", translated)])
    docs = plan["kbs"]["kb_papers_a"]["documents"]
    assert [d["sha256"] for d in docs] == [sha(original)]
    (gone,) = plan["excluded"]
    assert gone["reason"] == "中英对照翻译版，保留英文原版" and gone["file_id"] == "t1"
    assert gone["original"] == docs[0]["raw_name"]
    assert plan["translations_without_original"] == []


def test_translation_with_different_page_count_is_not_matched(tmp_path):
    # Different papers share a journal header, so the lead text is the same; page counts differ.
    lead = "SYNTH Shared journal header line for the whole issue of the proceedings volume twelve"
    originals = [paper_pdf(lead, pages=3, nonce="a"), paper_pdf(lead, pages=5, nonce="b")]
    translated = paper_pdf(lead, pages=7, cjk=True, nonce="zh")
    papers = [("o1", "a.pdf", originals[0]), ("o2", "b.pdf", originals[1]), ("t1", "c.compare.pdf", translated)]
    plan = _lit_plan(tmp_path, papers)
    docs = {d["sha256"]: d for d in plan["kbs"]["kb_papers_a"]["documents"]}
    assert set(docs) == {sha(d) for d in (*originals, translated)}
    assert plan["excluded"] == []
    assert docs[sha(translated)]["tags"] == ["译本"]
    assert [o["sha256"] for o in plan["translations_without_original"]] == [sha(translated)]
    assert "Translations kept without an original (1)" in render_md(plan)


def test_two_translated_copies_of_one_original_are_both_excluded(tmp_path):
    lead = "SYNTH Another cohort study first page about airway disease in a long running registry"
    papers = [
        ("o1", "x.pdf", paper_pdf(lead, pages=2, nonce="en")),
        ("t1", "x1.pdf", paper_pdf(lead, pages=2, cjk=True, nonce="z1")),
        ("t2", "x2.pdf", paper_pdf(lead, pages=2, cjk=True, nonce="z2")),
    ]
    plan = _lit_plan(tmp_path, papers)
    assert len(plan["kbs"]["kb_papers_a"]["documents"]) == 1
    assert sorted(e["file_id"] for e in plan["excluded"]) == ["t1", "t2"]


def test_translation_rule_only_applies_to_literature_kbs(tmp_path):
    lead = "SYNTH Textbook chapter first page about differential equations and their solutions"
    files = {
        "o1": _staged(tmp_path, "o1.pdf", paper_pdf(lead, pages=2, nonce="en")),
        "t1": _staged(tmp_path, "t1.pdf", paper_pdf(lead, pages=2, cjk=True, nonce="zh")),
    }
    rows = [row("KB-1", "o.pdf", "o1", ".pdf"), row("KB-1", "t.pdf", "t1", ".pdf")]
    plan = _plan(tmp_path, rows, files=files)
    assert len(plan["kbs"]["kb_textbooks"]["documents"]) == 2 and plan["excluded"] == []


def test_meaningless_filenames_get_names_from_the_first_page(tmp_path):
    title = "SYNTH Synthetic Title About Tumour Growth Dynamics"
    a = paper_pdf("SYNTH body line one", pages=2, title=title, header="Journal of Synthetic Things doi:10.1/x", nonce="a")
    b = paper_pdf("SYNTH other body", pages=2, title="SYNTH A Different Paper Title Entirely", nonce="b")
    no_text = paper_pdf("x", pages=1, nonce="c")
    papers = [("p1", "_.pdf", a), ("p2", "_.compare.pdf", b), ("p3", "_.pdf", no_text), ("p4", "(_).pdf", paper_pdf("SYNTH d", 1, title="SYNTH Punctuation Only Name Paper", nonce="d"))]
    plan = _lit_plan(tmp_path, papers)
    docs = {d["sha256"]: d for d in plan["kbs"]["kb_papers_a"]["documents"]}
    named = docs[sha(a)]
    assert named["name_source"] == "pdf_title"
    assert named["raw_name"] == f"{title}_{sha(a)[:8]}.pdf"
    assert docs[sha(b)]["raw_name"].startswith("SYNTH A Different Paper Title Entirely_")
    assert docs[sha(papers[3][2])]["raw_name"].startswith("SYNTH Punctuation Only Name Paper_")
    assert all(len(d["raw_name"].encode()) <= 255 for d in docs.values())
    again = _lit_plan(tmp_path, papers)
    assert [d["raw_name"] for d in again["kbs"]["kb_papers_a"]["documents"]] == [
        d["raw_name"] for d in plan["kbs"]["kb_papers_a"]["documents"]
    ]


def test_title_is_cut_at_a_word_boundary_and_sanitised(tmp_path):
    long_title = "SYNTH " + " ".join(["wordy"] * 40) + ' a/b:c?"d'
    text = kb_plan._clean_title(long_title)
    assert len(text) <= 120 and not text.endswith("wor") and text.split()[-1] == "wordy"
    assert kb_plan._clean_title('SYNTH x/y:z*?"<>|') == "SYNTH x y z"
    assert kb_plan._meaningless_stem("_.compare") and kb_plan._meaningless_stem("_") and not kb_plan._meaningless_stem("a")
    assert not kb_plan._meaningless_stem("802.99-2020") and not kb_plan._meaningless_stem("2012A")
    assert not kb_plan._meaningless_stem("1.2_")
    assert not kb_plan._meaningless_stem("中文")


def render_md(plan):
    return kb_plan.render_markdown(plan)


def test_stems_with_a_letter_or_digit_keep_their_filenames(tmp_path):
    papers = [
        ("a1", "802.99-2020.pdf", paper_pdf("SYNTH wireless standard", 1, title="SYNTH Wireless Standard Title", nonce="a")),
        ("a2", "2012A.pdf", paper_pdf("SYNTH modelling problem", 1, title="SYNTH Modelling Problem Title", nonce="b")),
        ("a3", "_.pdf", paper_pdf("SYNTH unnamed", 1, title="SYNTH Unnamed Paper Title Here", nonce="c")),
    ]
    docs = {d["sha256"]: d for d in _lit_plan(tmp_path, papers)["kbs"]["kb_papers_a"]["documents"]}
    assert docs[sha(papers[0][2])]["raw_name"] == "802.99-2020.pdf"
    assert docs[sha(papers[1][2])]["raw_name"] == "2012A.pdf"
    assert docs[sha(papers[2][2])]["name_source"] == "pdf_title"
    assert docs[sha(papers[0][2])]["name_source"] == "filename"


def _title(tmp_path, build):
    from tests._support.pdf_fixtures import PDFBuilder

    path = tmp_path / "t.pdf"
    doc = PDFBuilder()
    build(doc.add_page(width=595, height=842))
    doc.write(path)
    return kb_plan._title_from_pdf(path)


def test_title_joins_adjacent_lines_of_the_maximum_size(tmp_path):
    def build(page):
        page.text((50, 60), "SYNTH Journal of Synthetic Things 12 (2020) 1-9", fontsize=9)
        page.text((50, 120), "SYNTH A Long Title That Wraps Onto", fontsize=20)
        page.text((50, 146), "SYNTH A Second Line Of The Title", fontsize=20)
        page.text((50, 260), "SYNTH Another large but distant line", fontsize=20)
        page.text((50, 300), "SYNTH body text line of the abstract", fontsize=10)

    assert _title(tmp_path, build) == "SYNTH A Long Title That Wraps Onto SYNTH A Second Line Of The Title"


def test_title_restores_a_detached_drop_cap(tmp_path):
    def build(page):
        page.text((50, 150), "T", fontsize=44)
        page.text((85, 150), "HE continuous-time channel is a canonical model", fontsize=14)
        page.text((50, 300), "SYNTH body text line of the abstract here", fontsize=9)

    assert _title(tmp_path, build) == "THE continuous-time channel is a canonical model"


def test_title_skips_header_citation_and_run_together_lines(tmp_path):
    def build(page):
        page.text((50, 50), "ComputerMethodsandProgramsinBiomedicine230(2023)107340", fontsize=24)
        page.text((50, 90), "SYNTH Cite as Smith J. Things 2021; 4: 120-130", fontsize=22)
        page.text((50, 120), "SYNTH Open Access article about things", fontsize=22)
        page.text((50, 160), "Correspondence", fontsize=22)
        page.text((50, 200), "SYNTH The Real Title Of This Paper", fontsize=16)
        page.text((50, 300), "SYNTH body text line of the abstract here", fontsize=9)

    assert _title(tmp_path, build) == "SYNTH The Real Title Of This Paper"


def test_title_is_empty_when_only_headers_exist(tmp_path):
    def build(page):
        page.text((50, 60), "SYNTH Journal of Synthetic Things", fontsize=12)

    assert _title(tmp_path, build) == ""


def test_markdown_lists_every_derived_name(tmp_path):
    papers = [("a3", "_.pdf", paper_pdf("SYNTH unnamed", 1, title="SYNTH Unnamed Paper Title Here", nonce="c"))]
    text = render_md(_lit_plan(tmp_path, papers))
    assert "Names derived from the PDF first page (1)" in text and "SYNTH Unnamed Paper Title Here" in text


def test_compare_named_duplicate_without_cjk_is_excluded(tmp_path):
    lead = "SYNTH Continuous time channel paper first page about optical communication capacity"
    papers = [
        ("o1", "_.pdf", paper_pdf(lead, pages=13, nonce="orig")),
        ("c1", "_.compare.pdf", paper_pdf(lead, pages=13, nonce="dup")),
        ("c2", "_.compare.pdf", paper_pdf(lead, pages=12, nonce="other-pages")),
    ]
    plan = _lit_plan(tmp_path, papers)
    shas = {d["sha256"] for d in plan["kbs"]["kb_papers_a"]["documents"]}
    assert sha(papers[0][2]) in shas and sha(papers[1][2]) not in shas and sha(papers[2][2]) in shas
    (gone,) = plan["excluded"]
    assert gone["file_id"] == "c1" and gone["reason"] == "对照版重复，保留原版"


def test_compare_named_pdf_alone_is_kept(tmp_path):
    lead = "SYNTH Lonely compare file first page text about something quite specific here"
    plan = _lit_plan(tmp_path, [("c1", "x.compare.pdf", paper_pdf(lead, pages=2, nonce="x"))])
    assert len(plan["kbs"]["kb_papers_a"]["documents"]) == 1 and plan["excluded"] == []


# ---------------------------------------------------------------- override title

def _title_rows(tmp_path, ids):
    src = tmp_path / "src"
    data = paper_pdf("SYNTH lead text for the title override", title="Wrong Large Heading Line")
    for fid in ids:
        owui(src, fid, "_.pdf", data)
    return [row("KB-1", "_.pdf", fid, ".pdf") for fid in ids], sha(data)


def test_override_title_sets_raw_name_and_name_source(tmp_path):
    rows, digest = _title_rows(tmp_path, ["t1"])
    plan = _plan(
        tmp_path,
        rows,
        overrides=[{"match": {"file_id": "t1"}, "kb": "kb_textbooks", "title": "Real Title: a subtitle/part"}],
    )
    (doc,) = plan["kbs"]["kb_textbooks"]["documents"]
    assert doc["raw_name"] == f"Real Title a subtitle part_{digest[:8]}.pdf"
    assert doc["name_source"] == "doc_title"


def test_override_title_on_duplicate_file_ids_is_deterministic(tmp_path):
    rows, digest = _title_rows(tmp_path, ["t1", "t2"])
    entries = [{"match": {"file_id": fid}, "kb": "kb_textbooks", "title": "Same Title"} for fid in ("t1", "t2")]
    first = _plan(tmp_path, rows, overrides=entries)
    second = _plan(tmp_path, list(reversed(rows)), overrides=list(reversed(entries)))
    assert first == second
    (doc,) = first["kbs"]["kb_textbooks"]["documents"]
    assert doc["raw_name"] == f"Same Title_{digest[:8]}.pdf" and doc["name_source"] == "doc_title"
    assert [ref["file_id"] for ref in doc["upload_refs"]] == ["t1", "t2"]


def test_override_without_title_keeps_derived_name(tmp_path):
    rows, digest = _title_rows(tmp_path, ["t1"])
    plan = _plan(tmp_path, rows, overrides=[{"match": {"file_id": "t1"}, "kb": "kb_textbooks"}])
    (doc,) = plan["kbs"]["kb_textbooks"]["documents"]
    assert doc["name_source"] == "pdf_title" and doc["raw_name"].endswith(f"_{digest[:8]}.pdf")
    assert "Real" not in doc["raw_name"]


def test_title_keeps_a_drawn_space_after_a_large_initial(tmp_path):
    def build(page):
        page.text((50, 150), "A ", fontsize=44)
        page.text((85, 150), "TALE of two synthetic channels here", fontsize=14)
        page.text((50, 300), "SYNTH body text line of the abstract here", fontsize=9)

    assert _title(tmp_path, build) == "A TALE of two synthetic channels here"
