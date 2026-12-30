"""Read-only mastery snapshots."""

import unittest

import snapshot_v4 as V3

from tm.services.snapshot_view import MasterySnapshotView


class SnapshotViewTests(unittest.TestCase):
    def test_unavailable_snapshot_is_inactive(self):
        view = MasterySnapshotView.from_metadata(V3.metadata(V3.unavailable()))
        self.assertFalse(view.active)
        self.assertFalse(MasterySnapshotView.from_metadata({}).active)

    def test_the_view_resolves_ids_without_matching_names_or_falling_back(self):
        snapshot = V3.snapshot(
            V3.current("kp-b", "Synthetic current"),
            [V3.prerequisite("kp-a", "Synthetic prerequisite")],
        )
        view = MasterySnapshotView.from_metadata(V3.metadata(snapshot))
        points = {point["id"]: point for point in view.points()}
        self.assertEqual(points["kp-b"]["role"], "current")
        self.assertEqual(points["kp-a"]["role"], "prerequisite")
        self.assertNotIn("Synthetic current", points)
        self.assertNotIn("missing", points)
        self.assertEqual(view.current()["kp_id"], "kp-b")
