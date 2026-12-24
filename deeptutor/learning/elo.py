"""Elo mastery core.

Mastery is an Elo rating per ``(student, knowledge point)``. A question's
``level`` 1..5 maps to a fixed difficulty ``b``; the learner's rating ``θ``
moves by ``K · (s − p)`` where ``s`` is the observed score fraction. Every
threshold, weight and boundary lives on :class:`EloConfig`, so the pedagogy
knobs are visible in one place instead of scattered through the service.

The class is pure: no I/O, no clock, no learner data. The service owns seeding,
attempt counting and persistence.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any


class EloConfig:
    """Every Elo threshold in one object (class constants, never scattered)."""

    LEVEL_MIN = 1
    LEVEL_MAX = 5
    BASE_LEVEL_1 = 800.0
    LEVEL_STEP = 200.0
    SCALE = 400.0
    THETA0 = 1000.0

    K_EARLY = 96.0
    K_LATE = 48.0
    EARLY_K_ATTEMPTS = 5

    PROTECTION_THETA = 800.0
    ANTI_FARM_P = 0.9
    AI_NOISE_BAND = 0.1
    MIN_GRADE_CONFIDENCE = 0.8

    TIER_ENTERING = 1100.0
    TIER_FAMILIAR = 1400.0
    MASTERED_THETA = 1400.0
    TIER_NAMES = ("入门", "熟悉", "掌握")

    TARGET_OFFSET = 150.0

    LEGACY_LOW = 0.4
    LEGACY_HIGH = 0.8
    LEGACY_LOW_THETA = 900.0
    LEGACY_MID_THETA = 1200.0
    LEGACY_HIGH_THETA = 1450.0

    LEVEL01_ANCHORS: tuple[tuple[float, float], ...] = (
        (800.0, 0.0),
        (1100.0, 0.4),
        (1400.0, 0.8),
        (1600.0, 1.0),
    )

    DEFAULT_DIFFICULTY_LEVEL = 3
    DIFFICULTY_LEVELS: dict[str, int] = {"easy": 2, "medium": 3, "hard": 4}


class EloMastery:
    """Stateless Elo calculations over :class:`EloConfig`."""

    def __init__(self, config: type[EloConfig] = EloConfig) -> None:
        self.config = config

    def expected(self, theta: float, level: int) -> float:
        """Probability that a learner at *theta* scores a level-*level* item."""
        b = self.config.BASE_LEVEL_1 + self.config.LEVEL_STEP * (
            self._level(level) - self.config.LEVEL_MIN
        )
        exponent = (b - float(theta)) / self.config.SCALE
        exponent = max(-300.0, min(300.0, exponent))
        return 1.0 / (1.0 + 10.0**exponent)

    def delta(
        self,
        theta: float,
        level: int,
        s: float,
        n_prior_counted: int,
        ai_graded: bool,
        k: float | None = None,
    ) -> float:
        """Rating change for one counted attempt.

        ``s`` is the score fraction in ``[0, 1]``. ``n_prior_counted`` is the
        number of attempts that already counted on this objective, which is
        what selects the K value. The protection, anti-farming and AI noise
        band rules are applied before K is chosen.
        """
        score = max(0.0, min(1.0, float(s)))
        p = self.expected(theta, level)
        if ai_graded and abs(score - p) < self.config.AI_NOISE_BAND:
            return 0.0
        if float(theta) <= self.config.PROTECTION_THETA and score < p:
            return 0.0
        if p >= self.config.ANTI_FARM_P and score > p:
            return 0.0
        if k is None:
            k = self.k_for(n_prior_counted)
        return k * (score - p)

    def k_for(self, n_prior_counted: int) -> float:
        return (
            self.config.K_EARLY
            if max(0, int(n_prior_counted)) < self.config.EARLY_K_ATTEMPTS
            else self.config.K_LATE
        )

    def tier(self, theta: float) -> str:
        """``入门`` below 1100, ``熟悉`` from 1100 to 1400, ``掌握`` at 1400+."""
        value = float(theta)
        if value < self.config.TIER_ENTERING:
            return self.config.TIER_NAMES[0]
        if value < self.config.TIER_FAMILIAR:
            return self.config.TIER_NAMES[1]
        return self.config.TIER_NAMES[2]

    def is_mastered(self, theta: float) -> bool:
        return float(theta) >= self.config.MASTERED_THETA

    def target_level(self, theta: float) -> int:
        """The level whose ``b`` is nearest ``θ − TARGET_OFFSET``; ties go to the lower level."""
        target = float(theta) - self.config.TARGET_OFFSET
        best_level = self.config.LEVEL_MIN
        best_distance = float("inf")
        for level in range(self.config.LEVEL_MIN, self.config.LEVEL_MAX + 1):
            b = self.config.BASE_LEVEL_1 + self.config.LEVEL_STEP * (level - self.config.LEVEL_MIN)
            distance = abs(b - target)
            if distance < best_distance:
                best_distance = distance
                best_level = level
        return best_level

    def legacy_theta(self, level01: float | None, has_attempts: bool) -> float:
        """Map one pre-Elo 0..1 mastery score to a starting rating."""
        if not has_attempts or level01 is None:
            return self.config.THETA0
        value = float(level01)
        if value < self.config.LEGACY_LOW:
            return self.config.LEGACY_LOW_THETA
        if value < self.config.LEGACY_HIGH:
            return self.config.LEGACY_MID_THETA
        return self.config.LEGACY_HIGH_THETA

    def theta_to_level01(self, theta: float) -> float:
        """Piecewise-linear 0..1 display value, clamped at both ends."""
        value = float(theta)
        anchors = self.config.LEVEL01_ANCHORS
        if value <= anchors[0][0]:
            return anchors[0][1]
        for (left_theta, left_level), (right_theta, right_level) in zip(
            anchors, anchors[1:], strict=False
        ):
            if value <= right_theta:
                span = right_theta - left_theta
                return left_level + (right_level - left_level) * (value - left_theta) / span
        return anchors[-1][1]

    def difficulty_level(self, difficulty: Any) -> int:
        """Resolve a stored difficulty to a level; unknown/blank means level 3."""
        if isinstance(difficulty, bool):
            return self.config.DEFAULT_DIFFICULTY_LEVEL
        if isinstance(difficulty, int | float):
            return self._level(int(round(float(difficulty))))
        if isinstance(difficulty, str):
            text = difficulty.strip().lower()
            if text.isdigit():
                return self._level(int(text))
            mapped = self.config.DIFFICULTY_LEVELS.get(text)
            if mapped is not None:
                return mapped
        return self.config.DEFAULT_DIFFICULTY_LEVEL

    def _level(self, level: int) -> int:
        return max(self.config.LEVEL_MIN, min(self.config.LEVEL_MAX, int(level)))


__all__ = ["EloConfig", "EloMastery"]
