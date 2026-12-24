"""Evidence is bounded and logs carry check names only."""

import json
from pathlib import Path
from xml.etree import ElementTree

import teaching_pipe
from tm.infra.journal import Journal
from tm.services.conversation_context import TokenEstimate
from tm.services.writer_budget import evidence


RUNTIME = Path(__file__).resolve().parents[2] / "plugin/runtime"


def pipe(tmp_path):
    p = teaching_pipe.Pipe()
    p.valves.runtime_dir = str(RUNTIME)
    (tmp_path / "logs").mkdir()
    p._journal = Journal(str(tmp_path))

    async def noop(*a, **k):
        pass

    async def wait(job, *a, **k):
        return await job

    p._emit = p._stage = noop
    p._await_with_progress = wait
    return p


def records(tmp_path):
    return [json.loads(line) for line in (tmp_path / "logs/tm.log").read_text().splitlines()]


def test_ranked_evidence_cap_counts_xml_and_preserves_source_order():
    sources = ["[来源: 最高排名; 定义; 3; c1] " + "高<&" * 20000,
               "[来源: 低排名; 定义; 2; c2] " + "低" * 20000]
    src, before, after = evidence(sources, [], 12000)
    assert before > 48000 and after <= 12000
    parsed = ElementTree.fromstring(src)
    assert parsed[0].attrib["id"] == "1"
    assert parsed[0].text.startswith("高<&")
    assert parsed[1].attrib == {"id": "2", "status": "omitted"}
    assert TokenEstimate.of(src) <= 12000
    assert len(sources[0]) > 60000


def test_small_evidence_is_kept_whole():
    sources = ["来源甲", "来源乙"]
    src, before, after = evidence(sources, [], 12000)
    assert "来源甲" in src and "来源乙" in src and "omitted" not in src
    assert before == after


def test_digest_line_carries_no_question_or_answer_text(tmp_path):
    p = pipe(tmp_path)
    line = p._evidence_digest("u", "course", "topic", "math",
                              {"ok": True, "hard": [], "soft": []}, "PRIVATE_STUDENT", "PRIVATE_SOURCE")
    p._append_digest_log(line)
    assert "PRIVATE" not in line
    assert "PRIVATE" not in (tmp_path / "logs/evidence_digest.log").read_text()
