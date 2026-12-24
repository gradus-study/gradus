"""Elo core: the numeric rules, one table per rule. Synthetic inputs only."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.learning.elo import EloConfig, EloMastery


def _p(theta: float, level: int) -> float:
    b = 800 + 200 * (level - 1)
    return 1.0 / (1.0 + 10 ** ((b - theta) / 400))


@pytest.fixture
def elo() -> EloMastery:
    return EloMastery()


class TestExpected:
    @pytest.mark.parametrize(
        ("theta", "level", "expected"),
        [
            (1000.0, 3, _p(1000.0, 3)),
            (1000.0, 1, _p(1000.0, 1)),
            (1400.0, 5, _p(1400.0, 5)),
            (800.0, 1, 0.5),
        ],
    )
    def test_expected_probability(self, elo, theta, level, expected):
        assert elo.expected(theta, level) == pytest.approx(expected)


class TestDelta:
    @pytest.mark.parametrize(
        ("n_prior", "expected"),
        [
            (0, 96 * (1 - _p(1000.0, 3))),
            (1, 96 * (1 - _p(1000.0, 3))),
            (4, 96 * (1 - _p(1000.0, 3))),
            (5, 48 * (1 - _p(1000.0, 3))),
            (50, 48 * (1 - _p(1000.0, 3))),
        ],
    )
    def test_k_switches_after_five_counted_attempts(self, elo, n_prior, expected):
        assert elo.delta(1000.0, 3, 1.0, n_prior, ai_graded=False) == pytest.approx(expected)

    @pytest.mark.parametrize(
        ("theta", "level", "s"),
        [
            (800.0, 1, 0.2),
            (800.0, 2, 0.1),
            (700.0, 3, 0.0),
        ],
    )
    def test_protection_at_or_below_800_blocks_a_decrease(self, elo, theta, level, s):
        assert elo.delta(theta, level, s, 0, ai_graded=False) == 0.0

    def test_protection_does_not_block_above_800(self, elo):
        assert elo.delta(800.0001, 1, 0.49, 0, ai_graded=False) == pytest.approx(
            96 * (0.49 - _p(800.0001, 1))
        )

    def test_anti_farming_blocks_increase_at_high_expected(self, elo):
        p = _p(1300.0, 1)
        assert p >= EloConfig.ANTI_FARM_P
        assert elo.delta(1300.0, 1, 1.0, 5, ai_graded=False) == 0.0

    def test_anti_farming_does_not_block_a_wrong_answer(self, elo):
        assert elo.delta(1300.0, 1, 0.5, 5, ai_graded=False) == pytest.approx(
            48 * (0.5 - _p(1300.0, 1))
        )

    def test_ai_noise_band_suppresses_small_shift(self, elo):
        p = _p(1000.0, 3)
        assert abs(0.30 - p) < EloConfig.AI_NOISE_BAND
        assert elo.delta(1000.0, 3, 0.30, 0, ai_graded=True) == 0.0
        assert elo.delta(1000.0, 3, 0.30, 0, ai_graded=False) == pytest.approx(96 * (0.30 - p))

    def test_ai_noise_band_does_not_apply_outside_the_band(self, elo):
        p = _p(1000.0, 3)
        s = p + EloConfig.AI_NOISE_BAND + 0.001
        assert elo.delta(1000.0, 3, s, 0, ai_graded=True) == pytest.approx(96 * (s - p))


class TestTier:
    @pytest.mark.parametrize(
        ("theta", "tier"),
        [
            (0.0, "入门"),
            (1099.999, "入门"),
            (1100.0, "熟悉"),
            (1399.999, "熟悉"),
            (1400.0, "掌握"),
            (2400.0, "掌握"),
        ],
    )
    def test_tier_boundaries(self, elo, theta, tier):
        assert elo.tier(theta) == tier


class TestMasteryPace:
    def test_all_correct_at_target_level_masters_in_about_twenty_five_attempts(self, elo):
        theta, attempts = 1000.0, 0
        while theta < 1400.0 and attempts < 100:
            theta += elo.delta(theta, elo.target_level(theta), 1.0, attempts, ai_graded=False)
            attempts += 1
        assert abs(attempts - 25) <= 2


class TestTargetLevel:
    @pytest.mark.parametrize(
        ("theta", "level"),
        [
            (100.0, 1),
            (1050.0, 1),  # θ-150 = 900: tie -> lower level
            (1050.5, 2),
            (1000.0, 1),
            (1250.0, 2),  # tie at 1100 -> lower level
            (1250.5, 3),
            (1450.5, 4),
            (2000.0, 5),
        ],
    )
    def test_level_nearest_theta(self, elo, theta, level):
        assert elo.target_level(theta) == level

    def test_target_level_is_within_the_five_levels(self, elo):
        assert 1 <= elo.target_level(-10_000.0) <= 5
        assert 1 <= elo.target_level(10_000.0) <= 5


class TestLegacyMapping:
    @pytest.mark.parametrize(
        ("level01", "has_attempts", "theta"),
        [
            (0.0, True, 900.0),
            (0.39, True, 900.0),
            (0.4, True, 1200.0),
            (0.79, True, 1200.0),
            (0.8, True, 1450.0),
            (1.0, True, 1450.0),
            (0.0, False, 1000.0),
            (0.95, False, 1000.0),
            (None, True, 1000.0),
            (None, False, 1000.0),
        ],
    )
    def test_legacy_theta(self, elo, level01, has_attempts, theta):
        assert elo.legacy_theta(level01, has_attempts) == theta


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


class TestDifficultyLevel:
    @pytest.mark.parametrize(
        ("difficulty", "level"),
        [
            (None, 3),
            ("", 3),
            ("easy", 2),
            ("medium", 3),
            ("hard", 4),
            (1, 1),
            (5, 5),
            (0, 1),
            (9, 5),
            ("unexpected", 3),
        ],
    )
    def test_difficulty_defaults_to_level_three(self, elo, difficulty, level):
        assert elo.difficulty_level(difficulty) == level
