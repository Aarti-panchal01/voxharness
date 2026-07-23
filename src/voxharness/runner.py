"""Runner — drive a scenario through a connection and collect results.

This is the orchestrator: for each user turn it speaks the line, records the
agent's reply and latency, then after the call scores repetition (which is
inherently cross-turn) and naturalness. It holds no transport logic — that all
lives behind the :class:`~voxharness.drivers.base.AgentConnection`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .drivers.base import AgentConnection, NaturalnessJudge
from .metrics.latency import LatencyResult, evaluate_latency
from .metrics.naturalness import NaturalnessResult, evaluate_naturalness
from .metrics.repetition import RepetitionResult, detect_repetition
from .scenario import Scenario


@dataclass
class TurnResult:
    index: int
    user_text: str
    agent_transcript: str
    latency: LatencyResult
    naturalness: NaturalnessResult
    expect_no_repetition: bool
    repeated_with: int | None = None  # earlier turn index this one echoed

    @property
    def repetition_passed(self) -> bool:
        # A turn only fails repetition if it asked for the check AND repeated.
        if not self.expect_no_repetition:
            return True
        return self.repeated_with is None

    @property
    def passed_hard(self) -> bool:
        """Hard metrics = latency + repetition. These gate CI."""
        return self.latency.passed and self.repetition_passed


@dataclass
class RunResult:
    scenario: Scenario
    turns: list[TurnResult] = field(default_factory=list)
    repetition: RepetitionResult | None = None

    @property
    def hard_passed(self) -> bool:
        # A call with no measured turns (dropped/never-answered) is a failure,
        # not a pass. all([]) is True, which would greenlight a broken call.
        return bool(self.turns) and all(t.passed_hard for t in self.turns)

    @property
    def naturalness_passed(self) -> bool:
        return all(t.naturalness.passed for t in self.turns)

    @property
    def avg_latency_ms(self) -> float:
        if not self.turns:
            return 0.0
        return sum(t.latency.latency_ms for t in self.turns) / len(self.turns)

    @property
    def avg_naturalness(self) -> float:
        if not self.turns:
            return 0.0
        return sum(t.naturalness.score for t in self.turns) / len(self.turns)


def run_scenario(
    scenario: Scenario,
    connection: AgentConnection,
    judge: NaturalnessJudge,
) -> RunResult:
    """Play the scenario end to end and return a fully-scored result."""
    result = RunResult(scenario=scenario)

    # Phase 1: drive the call, one turn at a time, collecting raw replies.
    raw_transcripts: list[str] = []
    with connection:
        for i, turn in enumerate(scenario.turns):
            response = connection.send_user_utterance(turn.speak, scenario.language)
            raw_transcripts.append(response.transcript)

            latency = evaluate_latency(response.latency_ms, scenario.budget_for(turn))
            naturalness = evaluate_naturalness(
                judge.score(response.transcript, scenario.language),
                scenario.naturalness_min,
            )
            result.turns.append(
                TurnResult(
                    index=i,
                    user_text=turn.speak,
                    agent_transcript=response.transcript,
                    latency=latency,
                    naturalness=naturalness,
                    expect_no_repetition=turn.expect_no_repetition,
                )
            )

    # Phase 2: repetition is cross-turn, so score it once the call is done.
    repetition = detect_repetition(raw_transcripts, scenario.repetition_threshold)
    result.repetition = repetition
    for hit in repetition.hits:
        result.turns[hit.turn_index].repeated_with = hit.earlier_turn_index

    return result
