"""DeepTutor course block and the learner-store stand-in (unit level)."""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
for _path in (ROOT, PLUGIN):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from tm.services.course_source import DeepTutorCourse, ServiceCourseSource


def _block(status: str = "bound", **fields):
    course = {
        "schema": "deeptutor.course.v1",
        "status": status,
        "course_id": "crs-1" if status == "bound" else "",
        "canonical_name": "线性代数" if status == "bound" else "",
        "discipline": "math" if status == "bound" else "",
        "discipline_sub": "",
    }
    course.update(fields)
    return {
        "deeptutor": {
            "course_id": course["course_id"],
            "workspace_id": "ws-1",
            "superseded_turn_id": "turn-old",
            "course": course,
        }
    }


class _Owner:
    """Minimal Pipe stand-in: host, valves, log sink, kev stub."""

    def __init__(self) -> None:
        self._host = SimpleNamespace()
        self.valves = SimpleNamespace(enable_practice_cards=True)
        self.logs = []
        self.kev_calls = 0

    def _log(self, level, code, **kv):
        self.logs.append((level, code, kv))

    def _split_disc(self, raw):
        import teaching_pipe
        from tm.services.discipline import DisciplineResolver

        DisciplineResolver.DISC_ALIASES = teaching_pipe.Pipe.DISC_ALIASES
        DisciplineResolver.DISC_SUBS = teaching_pipe.Pipe.DISC_SUBS
        return DisciplineResolver.split_disc(raw)

    async def _kev_discipline(self, text):
        self.kev_calls += 1
        return "cs", "Kev 分类（cs 1.00）"


class DeepTutorCourseTests(unittest.TestCase):
    def test_bound_block_gives_name_key_and_discipline(self):
        course = DeepTutorCourse.from_metadata(_block(discipline_sub="clinical"))
        self.assertTrue(course.bound)
        self.assertEqual(course.course, "线性代数")
        self.assertEqual(course.course_key, "crs-1")
        self.assertEqual((course.discipline, course.discipline_sub), ("math", "clinical"))
        self.assertEqual(course.workspace_id, "ws-1")
        self.assertEqual(course.superseded_turn_id, "turn-old")

    def test_non_bound_statuses_and_missing_block_give_no_course(self):
        for metadata in (_block("pending"), _block("declined"), _block("none"), {}, None,
                         {"deeptutor": {"workspace_id": "w"}}, {"deeptutor": "bad"},
                         {"deeptutor": {"course": "bad"}}):
            course = DeepTutorCourse.from_metadata(metadata)
            self.assertFalse(course.bound, metadata)
            self.assertIsNone(course.course, metadata)
            self.assertEqual(course.course_key, "", metadata)

    def test_bound_without_id_or_name_is_not_bound(self):
        self.assertFalse(DeepTutorCourse.from_metadata(_block(course_id="")).bound)
        self.assertFalse(DeepTutorCourse.from_metadata(_block(canonical_name="")).bound)

    def test_non_string_fields_are_treated_as_empty(self):
        course = DeepTutorCourse.from_metadata(_block(discipline=None, canonical_name=7))
        self.assertFalse(course.bound)
        self.assertEqual(course.discipline, "")


class ServiceCourseSourceTests(unittest.TestCase):
    def test_bound_discipline_is_used_as_given_without_kev(self):
        for given in ("physics", "other", "medical"):
            owner = _Owner()
            source = ServiceCourseSource(owner)
            source.begin_turn(_block(discipline=given, discipline_sub="clinical" if given == "medical" else ""))
            discipline, label, sub = asyncio.run(source.discipline("任意问题"))
            self.assertEqual(discipline, given)
            self.assertIn("线性代数", label)
            self.assertEqual(owner.kev_calls, 0)
            if given == "medical":
                self.assertEqual(sub, "clinical")
                self.assertIn("clinical", label)

    def test_empty_discipline_or_unbound_falls_back_to_kev(self):
        for metadata in (_block(discipline=""), _block("pending"), {}):
            owner = _Owner()
            source = ServiceCourseSource(owner)
            source.begin_turn(metadata)
            discipline, _label, sub = asyncio.run(source.discipline("任意问题"))
            self.assertEqual((discipline, sub), ("cs", ""))
            self.assertEqual(owner.kev_calls, 1)

    def test_course_and_source(self):
        owner = _Owner()
        source = ServiceCourseSource(owner)
        source.begin_turn(_block())
        self.assertEqual(source.course_and_source()[0], "线性代数")
        source.begin_turn(_block("pending"))
        course, label = source.course_and_source()
        self.assertIsNone(course)
        self.assertIn("pending", label)

    def test_workspace_and_superseded_are_logged_only(self):
        owner = _Owner()
        source = ServiceCourseSource(owner)
        with self.assertLogs("teaching_manifold", level="INFO") as captured:
            source.begin_turn(_block())
        text = "\n".join(captured.output)
        self.assertIn("turn-old", text)
        self.assertIn("ws-1", text)
        codes = [code for _lvl, code, _kv in owner.logs]
        self.assertEqual(codes, ["deeptutor_course"])
        self.assertEqual(owner.logs[0][2]["superseded_turn_id"], "turn-old")

class BlockNormalisationTests(unittest.TestCase):
    """The block discipline goes through the split_disc path once per turn."""

    def _current(self, **fields):
        source = ServiceCourseSource(_Owner())
        return source.begin_turn(_block(**fields)), source

    def test_lowercase_alias_and_sub_validation(self):
        cases = (
            ({"discipline": "Math"}, ("math", "")),
            ({"discipline": "medicine", "discipline_sub": "Clinical"}, ("medical", "clinical")),
            ({"discipline": "医学", "discipline_sub": "anatomy"}, ("medical", "anatomy")),
            ({"discipline": "medical", "discipline_sub": "bogus"}, ("medical", "")),
            ({"discipline": "OTHER"}, ("other", "")),
            ({"discipline": ""}, ("", "")),
        )
        for fields, expected in cases:
            cur, _source = self._current(**fields)
            self.assertEqual((cur.discipline, cur.discipline_sub), expected, fields)

    def test_other_stays_literal_for_the_turn(self):
        _cur, source = self._current(discipline="Other")
        discipline, label, _sub = asyncio.run(source.discipline("q"))
        self.assertEqual(discipline, "other")
        self.assertIn("线性代数", label)

    def test_split_failure_keeps_lowercased_value_and_never_raises(self):
        owner = _Owner()
        owner._split_disc = lambda raw: (_ for _ in ()).throw(ValueError("boom"))
        cur = ServiceCourseSource(owner).begin_turn(_block(discipline="Physics"))
        self.assertEqual(cur.discipline, "physics")
        self.assertIn("deeptutor_course_discipline_unnormalised", [c for _l, c, _k in owner.logs])


class BlockWarningTests(unittest.TestCase):
    """v1 mismatches are logged as warnings; the course block wins; logging never fails a turn."""

    @staticmethod
    def _codes(owner):
        return [code for level, code, _kv in owner.logs if level == "warning"]

    def test_wrong_schema_is_unbound_with_warning(self):
        for schema in ("deeptutor.course.v2", "", None):
            owner = _Owner()
            metadata = _block()
            if schema is None:
                metadata["deeptutor"]["course"].pop("schema")
            else:
                metadata["deeptutor"]["course"]["schema"] = schema
            cur = ServiceCourseSource(owner).begin_turn(metadata)
            self.assertFalse(cur.bound, schema)
            self.assertIsNone(cur.course, schema)
            self.assertIn("deeptutor_course_schema_mismatch", self._codes(owner), schema)

    def test_bound_without_identity_warns(self):
        for fields in ({"course_id": ""}, {"canonical_name": ""}):
            owner = _Owner()
            cur = ServiceCourseSource(owner).begin_turn(_block(**fields))
            self.assertFalse(cur.bound)
            self.assertIn("deeptutor_course_bound_without_identity", self._codes(owner), fields)

    def test_top_level_course_id_mismatch_warns_and_block_wins(self):
        owner = _Owner()
        metadata = _block()
        metadata["deeptutor"]["course_id"] = "crs-other"
        cur = ServiceCourseSource(owner).begin_turn(metadata)
        self.assertEqual(cur.course_key, "crs-1")
        self.assertIn("deeptutor_course_course_id_mismatch", self._codes(owner))

    def test_consistent_blocks_do_not_warn(self):
        for metadata in (_block(), _block("pending"), _block("none"), {}):
            owner = _Owner()
            ServiceCourseSource(owner).begin_turn(metadata)
            self.assertEqual(self._codes(owner), [], metadata)

    def test_logging_failures_never_fail_the_turn(self):
        owner = _Owner()

        def broken_log(*_a, **_k):
            raise OSError("journal down")

        owner._log = broken_log
        metadata = _block(course_id="")
        metadata["deeptutor"]["course"]["schema"] = "bad"
        cur = ServiceCourseSource(owner).begin_turn(metadata)
        self.assertFalse(cur.bound)


class FrozenDisciplineTests(unittest.TestCase):
    """`other` counts as unconfirmed for the frozen discipline."""

    def test_frozen_discipline(self):
        source = ServiceCourseSource(_Owner())
        cases = (
            (_block(discipline="medical", discipline_sub="clinical"), ("medical", "clinical")),
            (_block(discipline="other"), ("", "")),
            (_block(discipline="OTHER"), ("", "")),
            (_block(discipline=""), ("", "")),
            (_block("pending"), ("", "")),
            ({}, ("", "")),
        )
        for metadata, expected in cases:
            source.begin_turn(metadata)
            self.assertEqual(source.frozen_discipline, expected, metadata)

    def test_other_is_still_the_turn_discipline(self):
        owner = _Owner()
        source = ServiceCourseSource(owner)
        source.begin_turn(_block(discipline="other"))
        self.assertEqual(asyncio.run(source.discipline("q"))[0], "other")
        self.assertEqual(owner.kev_calls, 0)


class CourseDisciplineChokePointTests(unittest.TestCase):
    """In service mode `course_discipline` never reads course_registry.json by name."""

    @staticmethod
    def _pipe(registry: Path, metadata=None):
        """A bare Pipe (host-module globals resolve) with only what the discipline/scope paths read."""
        import teaching_pipe
        from tm.services.discipline import DisciplineResolver

        pipe = teaching_pipe.Pipe.__new__(teaching_pipe.Pipe)
        pipe._host = SimpleNamespace()
        pipe._journal = None
        pipe.valves = SimpleNamespace(enable_kev_discipline=False)
        pipe._course_src = ServiceCourseSource(pipe)
        pipe._course_src.begin_turn(metadata or {})
        pipe._disc = DisciplineResolver(pipe)
        return pipe

    def setUp(self):
        import json
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.registry = Path(self._tmp.name) / "course_registry.json"
        self.registry.write_text(json.dumps({"courses": {
            "c1": {"course_name": "线性代数", "discipline": "cs"},
            "c2": {"course_name": "物理", "discipline": "physics"}}}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_service_bound_uses_block_discipline_not_registry(self):
        pipe = self._pipe(self.registry, _block(discipline="math"))
        self.registry.unlink()   # any registry read would now return nothing; block value must still come back
        self.assertEqual(pipe._course_discipline("线性代数"), "math")
        self.assertIsNone(pipe._course_discipline("物理"))
        self.assertIsNone(pipe._course_discipline(""))
        self.assertIsNone(pipe._course_discipline(None))

    def test_service_unbound_empty_or_other_discipline_is_none(self):
        for metadata in (_block("pending"), _block(discipline=""), _block(discipline="other"), {}):
            pipe = self._pipe(self.registry, metadata)
            self.assertIsNone(pipe._course_discipline("线性代数"), metadata)
            self.assertIsNone(pipe._course_discipline("物理"), metadata)

    def test_service_without_course_source_is_none(self):
        pipe = self._pipe(self.registry, _block())
        pipe._course_src = None
        self.assertIsNone(pipe._course_discipline("线性代数"))


class IdCapTests(unittest.TestCase):
    """Id length cap."""

    def test_free_form_ids_are_capped_at_128(self) -> None:
        meta = _block()
        meta["deeptutor"]["workspace_id"] = "w" * 500
        meta["deeptutor"]["superseded_turn_id"] = "t" * 500
        course = DeepTutorCourse.from_metadata(meta)
        self.assertEqual(len(course.workspace_id), 128)
        self.assertEqual(len(course.superseded_turn_id), 128)
        fields = course.log_fields()
        self.assertEqual(len(fields["workspace_id"]), 128)
        self.assertEqual(len(fields["superseded_turn_id"]), 128)

    def test_course_ids_are_capped_and_mismatch_check_still_consistent(self) -> None:
        meta = _block(course_id="c" * 300)
        meta["deeptutor"]["course_id"] = "c" * 300
        course = DeepTutorCourse.from_metadata(meta)
        self.assertEqual(len(course.course_id), 128)
        self.assertNotIn("course_id_mismatch", course.problems())



if __name__ == "__main__":
    unittest.main()
