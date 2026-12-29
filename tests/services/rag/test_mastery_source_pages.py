# Modified by the Gradus project, 2026.
"""Small proofs of page identity, selected-corpus retrieval and source-gated mastery."""

import io
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from deeptutor.learning import lesson_evidence as lessons
from deeptutor.learning.models import (
    KnowledgePoint,
    LearnerProfile,
    LearningModule,
    LearningProgress,
    PendingQuestion,
    TopicMetadata,
    TopicSource,
    TopicSourceKind,
)
from deeptutor.learning.service import LearningService, MasteryInteractionError
from deeptutor.learning.storage import LearningStore
from deeptutor.services.rag.source_pages import (
    SourcePageError,
    SourceRef,
    build_pdf_documents,
    persist_page_catalog,
    render_source_page,
    source_digest,
)
from deeptutor.utils import pdf_backend
from tests._support.pdf_fixtures import PDFBuilder, overlay_text, rotate_pdf


def _store_evidence(material):
    progress = material.store.load("path")
    scope_key, _ = lessons.scope_snapshot(material.store.get_topic("path"), progress, "kp")
    evidence = {
        "id": "stored-evidence",
        "schema_version": lessons.SCHEMA,
        "status": "ready",
        "objective_fingerprint": lessons.objective_fingerprint(progress, "kp"),
        "scope_fingerprint": scope_key,
        "sources": [{"ref": material.ref.model_dump(), "text": "Membrane lipids form a bilayer."}],
    }
    progress.lesson_evidence["kp"] = evidence
    progress.source_grounded = True
    material.store.save(progress)
    return evidence


def test_server_side_question_snapshot(material):
    evidence = _store_evidence(material)
    snapshot = lessons.question_snapshot(material.store, material.store.load("path"), "kp")
    assert snapshot == evidence
    snapshot["sources"].clear()
    assert material.store.load("path").lesson_evidence["kp"] == evidence
    service = LearningService(material.store)
    progress, interaction, _ = service.register_question(
        "path",
        PendingQuestion(
            question_id="q",
            knowledge_point_id="kp",
            module_id="m",
            prompt="What forms a bilayer?",
            expected_answer="lipids",
        ),
    )
    assert interaction.question.source_evidence["id"] == evidence["id"]
    from deeptutor.learning.pending import public_pending_question

    card = json.dumps(public_pending_question(interaction.question).to_dict())
    assert "source_evidence" not in card and "expected_answer" not in card
    assert "base64" not in json.dumps(progress.model_dump())
    graded, _, _ = service.grade_interaction("path", question_id="q", answer="lipids")
    assert len(graded.quiz_attempts) == 1


@pytest.mark.parametrize("coverage", [{"complete": False}, {"complete": True, "scope": "focus"}])
def test_partial_or_focused_evidence_cannot_authorize_assessment(material, coverage):
    evidence = _store_evidence(material)
    evidence["coverage"] = coverage
    progress = material.store.load("path")
    lessons.validate_evidence(material.store, progress, "kp", evidence, allow_partial=True)
    with pytest.raises(lessons.LessonUnavailable, match="assessment"):
        lessons.validate_evidence(material.store, progress, "kp", evidence)


def test_preserved_assessment_evidence_survives_a_partial_live_packet(material):
    evidence = _store_evidence(material)
    progress = material.store.load("path")
    progress.assessment_evidence["kp"] = evidence
    progress.lesson_evidence["kp"] = {
        **evidence,
        "id": "partial-evidence",
        "coverage": {"complete": False, "scope": "focus"},
    }
    assert lessons.question_snapshot(material.store, progress, "kp") == evidence


@pytest.fixture
def material(tmp_path, monkeypatch):
    raw = tmp_path / "kb" / "raw"
    raw.mkdir(parents=True)
    path = raw / "lesson.pdf"
    pdf = PDFBuilder()
    for number in range(72):
        page = pdf.add_page(width=300, height=200)
        page.text(
            (12, 20),
            "Membrane lipids form a bilayer." if number == 70 else f"Unrelated section {number}.",
        )
        if number == 70:
            page.rectangle((20, 50, 100, 130), color=(1, 0, 0), fill=(1, 0, 0))
            page.circle((230, 90), 32, color=(0, 0, 1), fill=(0, 0, 1))
    pdf.write(path)

    parsed = SimpleNamespace(
        blocks=[],
        markdown="Unlocated parser summary",
        engine="example_parser",
        parser_signature="test-v1",
    )
    documents = build_pdf_documents(path, parsed, raw.parent)
    storage = raw.parent / "parse_artifacts"
    storage.mkdir()
    persist_page_catalog(documents, storage)

    def resolve(kb, key):
        target = (raw / key).resolve()
        return (
            target
            if kb == "selected" and target.is_relative_to(raw.resolve()) and target.is_file()
            else None
        )

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_document_path", resolve)
    monkeypatch.setattr(
        "deeptutor.access.knowledge.resolve_for_rag",
        lambda kb, **_kwargs: (
            SimpleNamespace(
                base_dir=raw.parent.parent, name="kb", assigned=False, metadata={}
            )
            if kb == "selected" else None
        ),
    )
    monkeypatch.setattr(
        "deeptutor.access.knowledge.resolve_kb_in_scope",
        lambda kb, **_kwargs: SimpleNamespace(
            base_dir=raw.parent.parent, name="kb", assigned=False, metadata={}
        ) if kb == "selected" else None,
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.embedding_signature.signature_from_embedding_config", lambda: None
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_readers.read_library_statuses",
        lambda directories: {
            Path(directory): {"usable": True, "fulltext_version": "synthetic-service-version"}
            for directory in directories
        },
    )
    store = LearningStore(tmp_path / "learning")
    progress = LearningProgress(
        book_id="path",
        modules=[
            LearningModule(
                id="m",
                name="Cells",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id="kp",
                        name="Sejthártya szerkezete",
                        type="memory",
                        module_id="m",
                        topic_source_ids=["s"],
                    )
                ],
            )
        ],
    )
    store.save(progress)
    store.put_topic(
        TopicMetadata(path_id="path"),
        [
            TopicSource(
                id="s",
                kind=TopicSourceKind.FILE,
                label="Lesson",
                source_id="lesson.pdf",
                metadata={"kb_name": "selected", "path": "lesson.pdf"},
            )
        ],
    )
    ref = SourceRef(
        kb_ref="selected",
        document_key="lesson.pdf",
        source_digest=source_digest(path),
        page_index=70,
    )
    return SimpleNamespace(
        path=path,
        raw=raw,
        documents=documents,
        storage=storage,
        store=store,
        ref=ref,
        config=SimpleNamespace(model="gpt-4o", binding="custom"),
    )


def test_physical_pages_beyond_64_and_unlocated_text_preserved(material):
    pages = [d for d in material.documents if "page_index" in d.metadata]
    assert len(pages) == 72
    assert pages[70].metadata["page_index"] == 70
    assert pages[70].metadata["page"] == 71
    assert "bilayer" in pages[70].text
    assert material.documents[-1].metadata["page_status"] == "unlocated"
    assert "Unlocated parser summary" in material.documents[-1].text
    pixels = Image.open(io.BytesIO(render_source_page(material.ref)))
    assert pixels.width <= 2400 and pixels.width * pixels.height < 3_910_000


def test_text_only_objectives_keep_existing_route_and_old_pdf_question_is_rejected(material):
    material.path.unlink()
    (material.raw / "notes.txt").write_text("Text-only lesson", encoding="utf-8")
    progress = material.store.load("path")
    progress.source_grounded = True  # A different objective can have PDF evidence.
    material.store.put_topic(
        TopicMetadata(path_id="path"),
        [TopicSource(id="s", kind="knowledge_base", label="Text", source_id="selected")],
    )
    topic = material.store.get_topic("path")
    assert lessons.selected_scope(topic, progress, "kp") == {}
    lessons.validate_evidence(material.store, progress, "kp", {})
    with pytest.raises(lessons.LessonUnavailable, match="changed"):
        lessons.validate_evidence(material.store, progress, "kp", {"status": "ready"})


def test_every_selected_page_reaches_the_tutor_and_payload_is_bounded(material, monkeypatch):
    sources = [
        {"ref": material.ref.model_copy(update={"page_index": n}).model_dump()}
        for n in (68, 69, 70)
    ]
    message = lessons.image_message(sources)
    assert sum(p.get("type") == "image_url" for p in message["content"]) == 3
    assert all(
        part["image_url"]["url"].startswith("data:image/webp;base64,")
        for part in message["content"]
        if part.get("type") == "image_url"
    )
    monkeypatch.setattr(lessons, "render_source_page", lambda ref: b"x" * (5 * 1024 * 1024))
    with pytest.raises(lessons.LessonUnavailable, match="budget"):
        lessons.image_message(sources)


@pytest.mark.parametrize("crop", [(0, 0, 0, 1), (-1, 0, 1, 1), (0, 0, float("nan"), 1)])
def test_invalid_crops_rejected(material, crop):
    with pytest.raises(SourcePageError):
        render_source_page(material.ref.model_copy(update={"crop": crop}))


def test_rotated_page_and_safe_path_and_changed_source(material):
    rotate_pdf(material.path, 70, 90)

    ref = material.ref.model_copy(
        update={"source_digest": source_digest(material.path), "crop": (0, 0, 0.5, 1)}
    )
    assert render_source_page(ref)
    import numpy as np

    top = ref.model_copy(update={"crop": (0, 0, 1, 0.5)})
    rendered = Image.open(io.BytesIO(render_source_page(top))).convert("RGB")
    assert rendered.width / rendered.height == pytest.approx(4 / 3, rel=0.002)
    pixels = np.asarray(rendered)
    red = (pixels[:, :, 0] > 180) & (pixels[:, :, 1] < 80) & (pixels[:, :, 2] < 80)
    blue = (pixels[:, :, 2] > 180) & (pixels[:, :, 0] < 80) & (pixels[:, :, 1] < 80)
    assert red.mean() > 0.02 and blue.mean() < 0.001
    for changed in [
        material.ref,
        ref.model_copy(update={"document_key": "../../outside.pdf"}),
        ref.model_copy(update={"page_index": 500}),
        ref.model_copy(update={"kb_ref": "unselected"}),
    ]:
        with pytest.raises(SourcePageError):
            render_source_page(changed)


@pytest.mark.parametrize("change", ["objective", "source", "index", "selection"])
def test_stale_source_blocks_grading_without_erasing_history(material, monkeypatch, change):
    _store_evidence(material)
    service = LearningService(material.store)
    service.register_question(
        "path", PendingQuestion(question_id="q", knowledge_point_id="kp", expected_answer="lipids")
    )
    if change == "objective":
        progress = material.store.load("path")
        progress.modules[0].knowledge_points[0].name = "Unrelated objective"
        material.store.save(progress)
    elif change == "source":
        overlay_text(material.path, 70, (20, 185), "Changed after question registration")

    elif change == "index":
        catalog = json.loads((material.storage / "source_pages.json").read_text())
        catalog["pages"][0]["parser_signature"] = "replacement"
        (material.storage / "source_pages.json").write_text(json.dumps(catalog))
    else:
        material.store.put_topic(TopicMetadata(path_id="path"), [])
    before = material.store.load("path").model_dump()
    with pytest.raises(MasteryInteractionError):
        service.grade_interaction("path", question_id="q", answer="lipids")
    after = material.store.load("path").model_dump()
    assert after == before


def test_outline_reorder_keeps_evidence_identity(material):
    progress = material.store.load("path")
    first = lessons.objective_fingerprint(progress, "kp")
    progress.modules.reverse()
    progress.modules[0].order = 99
    assert lessons.objective_fingerprint(progress, "kp") == first


def test_missing_page_catalog_requires_explicit_reindex(material):
    (material.storage / "source_pages.json").unlink()
    with pytest.raises(lessons.LessonUnavailable, match="Re-index"):
        lessons.scope_snapshot(material.store.get_topic("path"), material.store.load("path"), "kp")
