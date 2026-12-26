"""The site's checks must keep covering this repository when the private ones are absent."""

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module  # dataclasses look their own module up
    spec.loader.exec_module(module)
    return module


drift = _load(ROOT / "docs/site/drift.py")
# build.py imports its neighbours by name, as it does when run as a script.
sys.path.insert(0, str(ROOT / "docs/site"))
diagrams = _load(ROOT / "docs/site/diagrams.py")
build = _load(ROOT / "docs/site/build.py")
Places = _load(ROOT / "docs/domain/map/places.py").Places

PLACES = {
    "app": {"shown": "app", "read": ["."]},
    "contracts": {"shown": "app/contracts", "read": ["./contracts"]},
    "ocr": {"shown": "ocr", "read": ["ocr"]},
    "viz": {"shown": "viz", "read": ["viz"]},
}


def _domain(**changes):
    relation = {
        "from": "a",
        "to": "b",
        "contracts": ["dt.search.v2", "dt.page.v1", "viz.render.v1"],
    }
    return {
        "contexts": [],
        "contracts_elsewhere": {},
        "deviations": [],
        "flows": [],
        "relations": [relation | changes],
    }


@pytest.fixture
def workspace(tmp_path):
    """Only this repository: there is no repos/ directory."""
    (tmp_path / "contracts").mkdir()
    for name in ("dt.search.v2", "dt.page.v1"):
        (tmp_path / f"contracts/{name}.json").write_text("{}", encoding="utf-8")
    (tmp_path / "code.py").write_text("handoff = False\nclass TurnPlan: ...\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    return tmp_path


def _places(root, allow_missing=True):
    return Places(PLACES, root, root, allow_missing)


def _contracts(root, domain):
    places = _places(root)
    files = drift.published(places)
    return drift.contracts(domain, files, drift.unreadable(domain, places, files))


def test_absent_repository_fails_unless_allowed(workspace):
    with pytest.raises(FileNotFoundError):
        drift.published(_places(workspace, allow_missing=False))
    assert _places(workspace).missing_repos() == ["ocr", "viz"]


def test_only_interfaces_of_the_absent_repository_are_skipped(workspace):
    assert _contracts(workspace, _domain()) == []

    (workspace / "contracts/dt.page.v1.json").rename(workspace / "contracts/dt.page.v2.json")
    problems = _contracts(workspace, _domain())
    assert len(problems) == 2
    assert "接口 dt.page.v1 对不上，现在是 dt.page.v2" in problems[0]
    assert "新接口 app/contracts/dt.page.v2.json 不在 contexts.yml 里" in problems[1]


def test_deleted_interface_of_this_repository_is_reported(workspace):
    (workspace / "contracts/dt.page.v1.json").unlink()
    assert "接口 dt.page.v1 对不上，已经删除" in _contracts(workspace, _domain())[0]


def test_stale_claims_about_this_repository_are_reported(workspace):
    places = _places(workspace)
    assert drift.still_true(_domain(still=["app/code.py", "handoff = False"]), places) == []
    assert drift.still_true(_domain(still=["viz/any.py", "x"]), places) == []
    assert drift.still_true(_domain(still=["app/code.py", "handoff = True"]), places)


def test_names_that_left_the_code_are_reported(workspace):
    pages = {"p.html": "<code>TurnPlan</code> <code>OldPlan</code>"}
    problems = drift.code_names(pages, _places(workspace))
    assert len(problems) == 1
    assert "没有 OldPlan" in problems[0]


# ---------------------------------------------------------------- drawings


def _context(key, part="支撑", **more):
    return {"id": key, "名称": key, "short": key, "子域": part, "planned": False} | more


def _map(gives="材料", **more):
    contexts = [
        _context("explanation", "核心", 一句话="讲懂"),
        _context("ui", 一句话="看和点"),
        _context("academic", 一句话="学到哪了"),
        _context("evidence", 一句话="找材料"),
        _context("accounts", "通用", 一句话="你是谁"),
    ]
    relations = [
        {"from": "explanation", "to": "evidence", "giver": "evidence", "gives": gives},
        {"from": "explanation", "to": "accounts", "gives": "编号"},
    ]
    domain = {"contexts": contexts, "relations": relations, "deviations": []} | more
    domain["by_id"] = {c["id"]: c for c in domain["contexts"]}
    return domain


def test_overview_draws_the_handovers_and_the_shared_modules():
    svg = diagrams.overview(_map(), lambda key: f"#map-{key}")
    assert ">材料</text>" in svg
    assert 'href="#map-shared"' in svg
    assert ">accounts</text>" in svg
    # Only handovers between the four drawn modules get an arrow.
    assert ">编号</text>" not in svg


def test_a_question_stored_on_its_way_to_explanation_is_drawn_as_one_arrow():
    domain = _map()
    domain["relations"] += [
        {"from": "ui", "to": "accounts", "gives": "问题"},
        {"from": "accounts", "to": "explanation", "gives": "对话记录"},
    ]
    svg = diagrams.overview(domain, str)
    assert ">问题</text>" in svg
    assert ">对话记录</text>" not in svg


def test_overview_refuses_what_it_has_no_room_for():
    with pytest.raises(diagrams.DrawingError, match="太长"):
        diagrams.overview(_map(gives="很长" * 40), str)
    domain = _map()
    domain["relations"].append({"from": "ui", "to": "academic", "gives": "点了什么"})
    with pytest.raises(diagrams.DrawingError, match="没有给 ui→academic 留箭头的位置"):
        diagrams.overview(domain, str)
    domain = _map()
    domain["contexts"].append(_context("billing"))
    domain["by_id"]["billing"] = domain["contexts"][-1]
    with pytest.raises(diagrams.DrawingError, match="billing在总图上没有位置"):
        diagrams.overview(domain, str)


def test_a_module_on_the_overview_says_what_it_leaves_to_others():
    context = _context("学务", 职责="管课程（见规则）。不讲内容")
    assert build.duties(context) == ("管课程（见规则）", "不讲内容")
    with pytest.raises(build.BuildError, match="最后一句要写不管什么"):
        build.duties(context | {"职责": "管课程。也判分"})


def test_steps_of_a_sequence_are_numbered_as_in_its_drawing():
    source = (
        "sequenceDiagram\n  participant A as 界面\n  participant B as 讲解\n  A->>B: 问题\n"
        "  loop 要材料\n    B->>B: 找\n  end\n  B-->>A: 回答\n"
    )
    listed = build.steps(source)
    assert '<li value="1"><b>界面 → 讲解</b><p>问题</p></li>' in listed
    assert "重复：要材料" in listed
    assert '<li value="2"><b>讲解</b>' in listed
    assert '<li value="3"><b>讲解 → 界面</b>' in listed


def test_a_drawing_older_than_its_mermaid_fails():
    blocks = ["```mermaid\nflowchart LR\n  a --> b\n```\n"] * len(build.FIGURES)
    body = '<pre><code class="language-mermaid">x</code></pre>\n' * len(build.FIGURES)
    with pytest.raises(build.BuildError, match=r"figures/outside\.svg 还是旧的"):
        build.drawings(body, "".join(blocks))
    with pytest.raises(build.BuildError, match="有 1 张 Mermaid 图"):
        build.drawings(body, blocks[0])


# ---------------------------------------------------------------- flows and every module


def _flow(*steps):
    listed = [{"from": a, "to": b, "gives": "东西", "what": "给它"} | more for a, b, more in steps]
    return {"id": "ask", "title": "问一句", "says": "问", "steps": listed}


def test_a_step_needs_modules_that_exist_and_a_relation_between_them():
    domain = _map()
    domain["flows"] = [_flow(("evidence", "explanation", {}), ("ui", "ui", {}))]
    assert drift.flows(domain) == []
    domain["flows"] = [_flow(("ui", "evidence", {}))]
    assert "ui → evidence，relations 里这两块没有关系" in drift.flows(domain)[0]
    domain["flows"] = [_flow(("ui", "ui", {}), ("ui", "evidense", {}))]
    assert drift.flows(domain) == [
        "contexts.yml：流程“问一句”第 2 步的 evidense 不是任何一块的 id。"
    ]


def test_a_step_is_dashed_when_nothing_between_its_modules_works_yet():
    domain = _map()
    flow = _flow(("evidence", "explanation", {}), ("explanation", "explanation", {}))
    handed = diagrams.handovers(domain)
    assert " todo" not in diagrams.sequence(flow, domain["by_id"], handed)
    domain["relations"][0]["undone"] = True
    handed = diagrams.handovers(domain)
    assert diagrams.sequence(flow, domain["by_id"], handed).count(" todo") == 1
    assert "还没接上" in build.flow_panel(flow, domain, handed)

    said = _flow(("explanation", "explanation", {"undone": "默认没打开"}))
    assert "还没做到：默认没打开。" in build.flow_panel(said, domain, handed)


def test_every_module_has_a_place_that_no_line_runs_through():
    domain = _map()
    with pytest.raises(diagrams.DrawingError, match="要有 at"):
        diagrams.whole(domain)
    spots = ([0, 0], [600, 0], [600, 200], [300, 200], [0, 200])
    for context, spot in zip(domain["contexts"], spots, strict=True):
        context["at"] = spot
    assert diagrams.whole(domain).count("data-ends") == 2
    # Halfway between explanation and accounts.
    domain["by_id"]["ui"]["at"] = [0, 100]
    with pytest.raises(diagrams.DrawingError, match="连线穿过了ui"):
        diagrams.whole(domain)
