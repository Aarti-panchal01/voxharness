"""Latency metric.

The number that matters for a phone call is time-to-first-audio: how long the
caller sits in dead air after they stop talking. voxharness compares that
measured value against the per-turn budget from the scenario.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class LatencyResult:
    latency_ms: float
    budget_ms: int
    passed: bool

    @property
    def headroom_ms(self) -> float:
        """Positive = under budget with room to spare; negative = over."""
        return self.budget_ms - self.latency_ms


def evaluate_latency(latency_ms: float, budget_ms: int) -> LatencyResult:
    return LatencyResult(
        latency_ms=latency_ms,
        budget_ms=budget_ms,
        passed=latency_ms <= budget_ms,
    )
