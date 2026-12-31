"""Synthetic tests for the independent read-only reference preflight."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.migrate import library_reference_preflight as preflight


def _inventory(tmp_path: Path) -> tuple[Path, Path, dict]:
    from deeptutor.knowledge.document_registry import register_library_document

    library = tmp_path / "synthetic-library"
    library.mkdir()
    metadata = library / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": "synthetic-label"}))
    register_library_document(metadata, "notes/book.pdf", document_id="opaque-document")
    register_library_document(metadata, "notes/other.pdf", document_id="opaque-other")
    payload = {
        "sources": [
            {
                "source_id": "synthetic-source",
                "kind": "synthetic",
                "library_label": "synthetic-label",
                "metadata_file": str(metadata),
                "document_keys": ["notes/book.pdf", "opaque-other"],
            }
        ]
    }
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps(payload))
    return inventory, metadata, payload


def test_preflight_resolves_explicit_registered_paths_and_ids_without_writes(tmp_path, capsys):
    inventory, metadata, _ = _inventory(tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    result = preflight.preflight(inventory)

    assert result == preflight.PreflightResult(sources=1, references=2)
    assert preflight.main(["--inventory", str(inventory)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "full_migration_ready": False,
        "mode": "read-only-reference-preflight",
        "read_only": True,
        "references": 2,
        "sources": 1,
    }
    assert metadata.exists()
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    ("target", "encoded"),
    [
        ("inventory", '{"sources":[],"sources":[]}'),
        ("inventory", '{"sources":[{"source_id":"x","source_id":"x"}]}'),
        ("inventory", '{"sources":[{"document_keys":[],"document_keys":[]}]}'),
        ("inventory", '{"sources":[{"metadata_file":"a","metadata_file":"b"}]}'),
        ("inventory", '{"sources":[{"extra":[{"nested":1,"nested":2}]}]}'),
        ("metadata", '{"library_search_label":"x","library_search_label":"x"}'),
        ("metadata", '{"library_search_documents":{},"library_search_documents":{}}'),
        ("metadata", '{"library_search_documents":{"book.pdf":{},"book.pdf":{}}}'),
        ("metadata", '{"library_search_documents":{"book.pdf":{"path":"a","path":"b"}}}'),
        (
            "metadata",
            '{"library_search_documents":{"book.pdf":{"document_id":"a","document_id":"b"}}}',
        ),
        ("metadata", '{"unrelated":[{"nested":{"key":1,"key":2}}]}'),
    ],
)
def test_duplicate_json_keys_are_rejected_at_every_level(tmp_path, target, encoded):
    inventory, metadata, _ = _inventory(tmp_path)
    path = inventory if target == "inventory" else metadata
    path.write_text(encoded)
    before = path.read_bytes()

    with pytest.raises(preflight.PreflightError, match="duplicate keys"):
        preflight.preflight(inventory)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("source_id", "source_id values must be unique"),
        ("library_label", "library_label values must be unique"),
        ("metadata_file", "metadata_file paths must be unique"),
    ],
)
def test_preflight_rejects_duplicate_inventory_values(tmp_path, field, message):
    inventory, _, payload = _inventory(tmp_path)
    source = {
        **payload["sources"][0],
        "source_id": "other-source",
        "library_label": "other-label",
        "metadata_file": str(tmp_path / "other.json"),
    }
    source[field] = payload["sources"][0][field]
    payload["sources"].append(source)
    inventory.write_text(json.dumps(payload))

    with pytest.raises(preflight.PreflightError, match=message):
        preflight.preflight(inventory)


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        (["notes/book.pdf", "notes/book.pdf"], "unique non-empty strings"),
        (["opaque-document", "opaque-document"], "unique non-empty strings"),
        (["notes/book.pdf", "opaque-document"], "repeated document_id"),
        (["unregistered-document"], "missing or ambiguous"),
        (["../outside.pdf"], "missing or ambiguous"),
        ([1], "unique non-empty strings"),
        ([""], "unique non-empty strings"),
        ("opaque-document", "unique non-empty strings"),
    ],
)
def test_invalid_or_duplicate_reference_keys_fail_closed(tmp_path, keys, message):
    inventory, _, payload = _inventory(tmp_path)
    payload["sources"][0]["document_keys"] = keys
    inventory.write_text(json.dumps(payload))

    with pytest.raises(preflight.PreflightError, match=message):
        preflight.preflight(inventory)


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (
            {
                "first.pdf": {"path": "first.pdf", "document_id": "same-id"},
                "second.pdf": {"path": "second.pdf", "document_id": "same-id"},
            },
            "document_id values must be unique",
        ),
        (
            {
                "first.pdf": {"path": "first.pdf", "document_id": "first-id"},
                "second.pdf": {"path": "first.pdf", "document_id": "second-id"},
            },
            "invalid entry",
        ),
        ({"../outside.pdf": {"path": "../outside.pdf", "document_id": "id"}}, "invalid entry"),
        ({".": {"path": ".", "document_id": "id"}}, "invalid entry"),
        ({"/absolute.pdf": {"path": "/absolute.pdf", "document_id": "id"}}, "invalid entry"),
        ({"folder//book.pdf": {"path": "folder//book.pdf", "document_id": "id"}}, "invalid entry"),
        ({"book.pdf": {"path": "book.pdf", "document_id": ""}}, "invalid entry"),
        ({"book.pdf": {"path": "book.pdf", "document_id": 123}}, "invalid entry"),
        ({"book.pdf": None}, "invalid entry"),
    ],
)
def test_malformed_registry_paths_and_duplicate_ids_fail_closed(tmp_path, entries, message):
    inventory, metadata, _ = _inventory(tmp_path)
    metadata.write_text(
        json.dumps(
            {
                "library_search_label": "synthetic-label",
                "library_search_documents": entries,
            }
        )
    )
    before = metadata.read_bytes()

    with pytest.raises(preflight.PreflightError, match=message):
        preflight.preflight(inventory)
    assert metadata.read_bytes() == before


def test_preflight_rejects_document_ids_reused_across_listed_registries(tmp_path):
    inventory, metadata, payload = _inventory(tmp_path)
    other = tmp_path / "other-metadata.json"
    other.write_text(metadata.read_text().replace("synthetic-label", "other-label"))
    payload["sources"].append(
        {
            **payload["sources"][0],
            "source_id": "other-source",
            "library_label": "other-label",
            "metadata_file": str(other),
        }
    )
    inventory.write_text(json.dumps(payload))

    with pytest.raises(preflight.PreflightError, match="registered more than once"):
        preflight.preflight(inventory)


def test_reference_that_matches_a_path_and_another_documents_id_is_ambiguous(tmp_path):
    inventory, metadata, payload = _inventory(tmp_path)
    value = json.loads(metadata.read_text())
    value["library_search_documents"]["opaque-document"] = {
        "path": "opaque-document",
        "document_id": "third-id",
    }
    metadata.write_text(json.dumps(value))
    payload["sources"][0]["document_keys"] = ["opaque-document"]
    inventory.write_text(json.dumps(payload))

    with pytest.raises(preflight.PreflightError, match="missing or ambiguous"):
        preflight.preflight(inventory)


@pytest.mark.parametrize("target", ["inventory", "metadata"])
@pytest.mark.parametrize("encoded", ["not JSON", "[]", '{"unrelated": NaN}'])
def test_malformed_json_never_produces_a_success_report(tmp_path, capsys, target, encoded):
    inventory, metadata, _ = _inventory(tmp_path)
    path = inventory if target == "inventory" else metadata
    path.write_text(encoded)

    assert preflight.main(["--inventory", str(inventory)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("preflight refused:")
    assert str(tmp_path) not in captured.err


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"sources": {}}, "sources must be a list"),
        ({"sources": [{}]}, "exactly the declared fields"),
    ],
)
def test_invalid_inventory_shape_is_refused(tmp_path, value, message):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(value))

    with pytest.raises(preflight.PreflightError, match=message):
        preflight.preflight(path)


@pytest.mark.parametrize("value", ["relative.json", "/synthetic/../metadata.json"])
def test_metadata_path_must_be_canonical_and_absolute(tmp_path, value):
    inventory, _, payload = _inventory(tmp_path)
    payload["sources"][0]["metadata_file"] = value
    inventory.write_text(json.dumps(payload))

    with pytest.raises(preflight.PreflightError, match="canonical absolute path"):
        preflight.preflight(inventory)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"library_search_label": "wrong-label"}, "library label does not match"),
        ({"library_search_label": "synthetic-label"}, "registry is missing"),
        (
            {"library_search_label": "synthetic-label", "library_search_documents": []},
            "registry is missing",
        ),
    ],
)
def test_metadata_requires_the_explicit_label_and_a_registry(tmp_path, value, message):
    inventory, metadata, _ = _inventory(tmp_path)
    metadata.write_text(json.dumps(value))
    with pytest.raises(preflight.PreflightError, match=message):
        preflight.preflight(inventory)


def test_missing_input_is_not_created(tmp_path):
    missing = tmp_path / "absent.json"
    with pytest.raises(preflight.PreflightError, match="readable"):
        preflight.preflight(missing)
    assert not missing.exists()


def test_source_identity_must_be_a_nonempty_string(tmp_path):
    inventory, _, payload = _inventory(tmp_path)
    payload["sources"][0]["source_id"] = None
    inventory.write_text(json.dumps(payload))
    with pytest.raises(preflight.PreflightError, match="non-empty strings"):
        preflight.preflight(inventory)


@pytest.mark.parametrize("changed", ["metadata", "inventory", "reader", "label"])
def test_changes_during_preflight_are_refused(tmp_path, monkeypatch, changed):
    inventory, metadata, _ = _inventory(tmp_path)
    original = preflight.document_registry

    def concurrent_read(path):
        registered = original(path)
        if changed == "reader":
            registered["opaque-document"] = {
                "path": "different.pdf",
                "document_id": "opaque-document",
            }
        elif changed == "label":
            monkeypatch.setattr(preflight, "ensure_library_label", lambda _path: "different")
        else:
            target = metadata if changed == "metadata" else inventory
            target.write_bytes(target.read_bytes() + b"\n")
        return registered

    monkeypatch.setattr(preflight, "document_registry", concurrent_read)
    with pytest.raises(preflight.PreflightError, match="changed during preflight"):
        preflight.preflight(inventory)


def test_backend_read_failure_is_reported_without_file_details(tmp_path, monkeypatch, capsys):
    from deeptutor.knowledge.metadata import MetadataReadError

    inventory, _, _ = _inventory(tmp_path)

    def failed_read(_path):
        raise MetadataReadError("synthetic private path")

    monkeypatch.setattr(preflight, "document_registry", failed_read)
    assert preflight.main(["--inventory", str(inventory)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "preflight refused: backend registration could not be read safely\n"


def test_metadata_must_not_be_the_inventory_itself(tmp_path):
    inventory, _, payload = _inventory(tmp_path)
    payload["sources"][0]["metadata_file"] = str(inventory)
    inventory.write_text(json.dumps(payload))
    with pytest.raises(preflight.PreflightError, match="paths must be unique"):
        preflight.preflight(inventory)


def test_preflight_refuses_non_absolute_or_symlink_input_paths(tmp_path):
    inventory, _, _ = _inventory(tmp_path)
    with pytest.raises(preflight.PreflightError, match="absolute"):
        preflight.preflight(Path("relative-inventory.json"))

    link = tmp_path / "inventory-link.json"
    link.symlink_to(inventory)
    with pytest.raises(preflight.PreflightError, match="symbolic links"):
        preflight.preflight(link)


@pytest.mark.parametrize("input_kind", ["inventory", "metadata"])
def test_embedded_nul_path_is_reported_without_paths_or_traceback(tmp_path, capsys, input_kind):
    inventory, metadata, payload = _inventory(tmp_path)
    invalid_path = str(tmp_path / "private\0metadata.json")
    if input_kind == "inventory":
        inventory = Path(invalid_path)
    else:
        payload["sources"][0]["metadata_file"] = invalid_path
        inventory.write_text(json.dumps(payload))
    before = metadata.read_bytes()

    assert preflight.main(["--inventory", str(inventory)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"preflight refused: {input_kind} must contain readable, unique-key JSON\n"
    )
    assert metadata.read_bytes() == before


@pytest.mark.parametrize("input_kind", ["inventory", "metadata"])
@pytest.mark.parametrize("check_parent", [False, True])
def test_symlink_check_oserror_is_reported_without_paths_or_traceback(
    tmp_path, monkeypatch, capsys, input_kind, check_parent
):
    inventory, metadata, _ = _inventory(tmp_path)
    path = inventory if input_kind == "inventory" else metadata
    failing_path = path.parent if check_parent else path
    original = Path.is_symlink

    def failed_check(self):
        if self == failing_path:
            raise OSError(13, "synthetic private symlink error", str(self))
        return original(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "is_symlink", failed_check)
        assert preflight.main(["--inventory", str(inventory)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"preflight refused: {input_kind} must contain readable, unique-key JSON\n"
    )
    assert str(tmp_path) not in captured.err
    assert str(failing_path) not in captured.err
    assert "synthetic private symlink error" not in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("link_parent", [False, True])
def test_metadata_symlink_or_symlink_parent_is_refused(tmp_path, link_parent):
    inventory, metadata, payload = _inventory(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(metadata.parent if link_parent else metadata)
    payload["sources"][0]["metadata_file"] = str(link / metadata.name if link_parent else link)
    inventory.write_text(json.dumps(payload))

    with pytest.raises(preflight.PreflightError, match="symbolic links"):
        preflight.preflight(inventory)


def test_empty_inventory_only_reports_its_limited_empty_scope(tmp_path):
    inventory = tmp_path / "inventory.json"
    inventory.write_text('{"sources":[]}')
    assert preflight.preflight(inventory) == preflight.PreflightResult(sources=0, references=0)


@pytest.mark.parametrize("option", ["--apply", "--restore", "--backup", "--adapter"])
def test_cli_does_not_accept_write_or_adapter_options(tmp_path, option):
    inventory, _, _ = _inventory(tmp_path)
    with pytest.raises(SystemExit) as error:
        preflight.main(["--inventory", str(inventory), option])
    assert error.value.code == 2


@pytest.mark.parametrize("target", ["inventory", "metadata"])
@pytest.mark.parametrize("number", ["1e999", "-1e999"])
def test_exponent_overflow_is_rejected_before_registry_access(
    tmp_path, monkeypatch, target, number
):
    inventory, metadata, _ = _inventory(tmp_path)
    path = inventory if target == "inventory" else metadata
    path.write_text('{"nested":[' + number + "]}")
    before = path.read_bytes()

    def unexpected_read(_path):
        pytest.fail("non-finite JSON reached the backend registration reader")

    monkeypatch.setattr(preflight, "document_registry", unexpected_read)
    with pytest.raises(preflight.PreflightError, match="non-finite"):
        preflight.preflight(inventory)
    assert path.read_bytes() == before


def test_finite_metadata_numbers_remain_valid_and_unchanged(tmp_path):
    inventory, metadata, _ = _inventory(tmp_path)
    payload = json.loads(metadata.read_text())
    payload["extra"] = {"large": 1.2e100, "small": -1.2e-100}
    metadata.write_text(json.dumps(payload))
    before = metadata.read_bytes()
    assert preflight.preflight(inventory) == preflight.PreflightResult(sources=1, references=2)
    assert metadata.read_bytes() == before


@pytest.mark.parametrize("invalid", ["hard-link", "directory", "fifo"])
def test_all_metadata_file_types_and_link_counts_are_checked_before_any_are_read(
    tmp_path, monkeypatch, invalid
):
    inventory, metadata, payload = _inventory(tmp_path)
    other = tmp_path / "other-library" / "metadata.json"
    other.parent.mkdir()
    if invalid == "hard-link":
        other.write_bytes(metadata.read_bytes())
        os.link(other, tmp_path / "metadata-alias")
    elif invalid == "directory":
        other.mkdir()
    else:
        os.mkfifo(other, mode=0o600)
    payload["sources"].append(
        {
            **payload["sources"][0],
            "source_id": "other-source",
            "library_label": "other-label",
            "metadata_file": str(other),
        }
    )
    inventory.write_text(json.dumps(payload))
    read_bytes = Path.read_bytes

    def guarded(path):
        if path.name == "metadata.json":
            pytest.fail("metadata was read before validating all file types and link counts")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    with pytest.raises(preflight.PreflightError, match="unaliased regular file"):
        preflight.preflight(inventory)
