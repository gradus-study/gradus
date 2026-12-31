"""Independent generation cannot overwrite a published nested stream contract."""

import json
from pathlib import Path
import runpy
import sys

import pytest


@pytest.fixture
def exporter(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[2] / "scripts/export_contracts.py"
    main = runpy.run_path(str(script))["main"]
    namespace = main.__globals__
    monkeypatch.setitem(namespace, "ROOT", tmp_path / "tutor")
    monkeypatch.setitem(namespace, "build_examples", lambda: {
        "tm.learning_event.v6/event.synthetic.json": {"schema": "tm.learning_event.v6"},
        "tm.stream_event.v11/event.synthetic.json": {"schema": "tm.learning_event.v6"},
    })
    return main, tmp_path / "contracts", namespace


def test_nested_breaking_change_refuses_the_whole_export_before_writes(exporter, monkeypatch, capsys):
    main, target, namespace = exporter
    target.mkdir()
    stream = namespace["build_schema_documents"]()["tm.stream_event.v11.json"]
    stream["$defs"]["LearningEvent"]["properties"]["schema"] = {
        "type": "string",
        "pattern": r"^tm\.learning_event\.v5(\.\d+)*$",
    }
    path = target / "tm.stream_event.v11.json"
    path.write_text(json.dumps(stream))
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["export_contracts.py"])

    assert main() == 1

    assert "upgrade the stream contract" in capsys.readouterr().err
    assert path.read_bytes() == before
    assert list(target.iterdir()) == [path]


def test_selected_learning_contract_preserves_other_families(exporter, monkeypatch):
    main, target, _namespace = exporter
    old_example = target / "examples/tm.stream_event.v10/event.synthetic.json"
    old_example.parent.mkdir(parents=True)
    old_example.write_text('{"schema":"tm.learning_event.v5"}\n')
    monkeypatch.setattr(
        sys, "argv", ["export_contracts.py", "--contract", "tm.learning_event.v6"]
    )

    assert main() == 0

    assert old_example.read_text() == '{"schema":"tm.learning_event.v5"}\n'
    assert json.loads((target / "tm.learning_event.v6.json").read_text())["$id"] == (
        "urn:gradus:contract:tm.learning_event.v6"
    )
    assert json.loads(
        (target / "examples/tm.learning_event.v6/event.synthetic.json").read_text()
    ) == {"schema": "tm.learning_event.v6"}
    monkeypatch.setattr(
        sys, "argv", ["export_contracts.py", "--contract", "tm.learning_event.v6", "--check"]
    )
    assert main() == 0


def test_unknown_contract_cannot_generate_or_remove_files(exporter, monkeypatch, capsys):
    main, target, _namespace = exporter
    monkeypatch.setattr(sys, "argv", ["export_contracts.py", "--contract", "tm.unknown.v1"])

    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code == 2
    assert "--contract must name a current tutor contract" in capsys.readouterr().err
    assert not target.exists()


def test_full_export_preserves_published_stream_schema_and_examples(exporter, monkeypatch):
    main, target, _namespace = exporter
    old_schema = target / "tm.stream_event.v10.json"
    old_example = target / "examples/tm.stream_event.v10/event.synthetic.json"
    old_example.parent.mkdir(parents=True)
    old_schema.write_text('{"published":"v10"}\n')
    old_example.write_text('{"schema":"tm.learning_event.v5"}\n')
    monkeypatch.setattr(sys, "argv", ["export_contracts.py"])

    assert main() == 0

    assert old_schema.read_bytes() == b'{"published":"v10"}\n'
    assert old_example.read_bytes() == b'{"schema":"tm.learning_event.v5"}\n'
    current = json.loads((target / "tm.stream_event.v11.json").read_text())
    assert current["$id"] == "urn:gradus:contract:tm.stream_event.v11"
    assert current["$defs"]["LearningEvent"]["properties"]["schema"]["pattern"] == (
        r"^tm\.learning_event\.v6(\.\d+)*$"
    )


def test_schema_only_selection_never_builds_examples(exporter, monkeypatch):
    main, target, namespace = exporter

    def unexpected_examples():
        pytest.fail("schema-only generation must not start the example service")

    monkeypatch.setitem(namespace, "build_examples", unexpected_examples)
    monkeypatch.setattr(
        sys, "argv",
        ["export_contracts.py", "--contract", "tm.learning_event.v6", "--schemas-only"],
    )

    assert main() == 0

    assert [path.name for path in target.iterdir()] == ["tm.learning_event.v6.json"]
