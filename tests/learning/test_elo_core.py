"""Elo core: the numeric rules, one table per rule. Synthetic inputs only."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.learning.elo import EloMastery




@pytest.fixture
def elo() -> EloMastery:
    return EloMastery()










class TestThetaToLevel01:
    @pytest.mark.parametrize(
        ("theta", "level01"),
        [
            (500.0, 0.0),
            (800.0, 0.0),
            (950.0, 0.2),
            (1100.0, 0.4),
            (1250.0, 0.6),
            (1400.0, 0.8),
            (1500.0, 0.9),
            (1600.0, 1.0),
            (1700.0, 1.0),
        ],
    )
    def test_piecewise_linear_anchors(self, elo, theta, level01):
        assert elo.theta_to_level01(theta) == pytest.approx(level01)
