"""Read-only projection of historical ratings for course navigation and display."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations


class EloConfig:
    """Historical mastery threshold and display anchors."""

    MASTERED_THETA = 1400.0

    LEVEL01_ANCHORS: tuple[tuple[float, float], ...] = (
        (800.0, 0.0),
        (1100.0, 0.4),
        (1400.0, 0.8),
        (1600.0, 1.0),
    )

    DIFFICULTY_LEVELS: dict[str, int] = {"easy": 2, "medium": 3, "hard": 4}


class EloMastery:
    """Stateless Elo calculations over :class:`EloConfig`."""

    def __init__(self, config: type[EloConfig] = EloConfig) -> None:
        self.config = config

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


__all__ = ["EloConfig", "EloMastery"]
