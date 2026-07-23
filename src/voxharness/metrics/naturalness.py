"""Naturalness metric.

The softest of the three: a 0..100 score for how human vs robotic a reply
sounds, produced by a :class:`~voxharness.drivers.base.NaturalnessJudge`.
Because it is a model judgement (non-deterministic in real mode), the harness
treats it as a warning by default and only fails the build on it when the
caller opts in with ``--fail-on-naturalness``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class NaturalnessResult:
    score: float
    minimum: float
    passed: bool


def evaluate_naturalness(score: float, minimum: float) -> NaturalnessResult:
    return NaturalnessResult(score=score, minimum=minimum, passed=score >= minimum)
