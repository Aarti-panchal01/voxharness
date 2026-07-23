"""Scenario loading and validation.

A scenario is a small YAML file describing a scripted call: an ordered list
of user turns, each with what to say and what to assert about the agent's
reply. Keeping this a plain data format (not code) is deliberate — a scenario
is a test fixture a non-Python teammate can read and edit.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import yaml

DEFAULT_LATENCY_BUDGET_MS = 1400
DEFAULT_NATURALNESS_MIN = 70.0
DEFAULT_REPETITION_THRESHOLD = 0.85

# Bounds — a scenario is untrusted input on the open /media endpoint, so cap it.
MAX_TURNS = 100
MAX_SPEAK_CHARS = 2000

# Languages the real Sarvam drivers are wired for. Mock mode accepts anything.
SUPPORTED_LANGUAGES = {"hindi", "kannada", "telugu", "tamil", "english"}


class ScenarioError(ValueError):
    """Raised when a scenario file is malformed."""


@dataclass
class Turn:
    """One user utterance and the assertions attached to the agent's reply."""

    speak: str
    expect_response_within_ms: int | None = None
    expect_no_repetition: bool = False


@dataclass
class Scenario:
    name: str
    language: str
    turns: list[Turn]
    naturalness_min: float = DEFAULT_NATURALNESS_MIN
    repetition_threshold: float = DEFAULT_REPETITION_THRESHOLD
    wait_for_greeting: bool = False
    version: int = 1
    source_path: str | None = field(default=None, compare=False)

    def budget_for(self, turn: Turn) -> int:
        """Latency budget for a turn, falling back to the default."""
        return turn.expect_response_within_ms or DEFAULT_LATENCY_BUDGET_MS


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ScenarioError(msg)


def parse_scenario(data: Any, source_path: str | None = None) -> Scenario:
    """Validate a raw parsed dict into a Scenario. Kept separate from file IO
    so it is trivially unit-testable."""
    _require(isinstance(data, dict), "scenario must be a YAML mapping at the top level")

    name = data.get("name")
    _require(isinstance(name, str) and name.strip(), "scenario needs a non-empty 'name'")

    language = str(data.get("language", "english")).strip().lower()
    _require(bool(language), "scenario 'language' must not be empty")

    raw_turns = data.get("turns")
    _require(isinstance(raw_turns, list) and raw_turns, "scenario needs a non-empty 'turns' list")
    _require(
        len(raw_turns) <= MAX_TURNS,
        f"scenario has {len(raw_turns)} turns; the maximum is {MAX_TURNS}",
    )

    turns: list[Turn] = []
    for i, raw in enumerate(raw_turns):
        _require(isinstance(raw, dict), f"turn {i} must be a mapping")
        speak = raw.get("speak")
        _require(isinstance(speak, str) and speak.strip(), f"turn {i} needs a non-empty 'speak'")
        _require(
            len(speak) <= MAX_SPEAK_CHARS,
            f"turn {i} 'speak' exceeds {MAX_SPEAK_CHARS} characters",
        )

        budget = raw.get("expect_response_within_ms")
        if budget is not None:
            _require(
                isinstance(budget, int) and budget > 0,
                f"turn {i} 'expect_response_within_ms' must be a positive integer",
            )

        expect_no_rep = raw.get("expect_no_repetition", False)
        _require(
            isinstance(expect_no_rep, bool),
            f"turn {i} 'expect_no_repetition' must be true/false",
        )
        turns.append(
            Turn(
                speak=speak.strip(),
                expect_response_within_ms=budget,
                expect_no_repetition=expect_no_rep,
            )
        )

    naturalness_min = float(data.get("naturalness_min", DEFAULT_NATURALNESS_MIN))
    _require(0 <= naturalness_min <= 100, "'naturalness_min' must be between 0 and 100")

    repetition_threshold = float(data.get("repetition_threshold", DEFAULT_REPETITION_THRESHOLD))
    _require(0 < repetition_threshold <= 1, "'repetition_threshold' must be between 0 and 1")

    wait_for_greeting = data.get("wait_for_greeting", False)
    _require(isinstance(wait_for_greeting, bool), "'wait_for_greeting' must be true/false")

    version = int(data.get("version", 1))

    return Scenario(
        name=name.strip(),
        language=language,
        turns=turns,
        naturalness_min=naturalness_min,
        repetition_threshold=repetition_threshold,
        wait_for_greeting=wait_for_greeting,
        version=version,
        source_path=source_path,
    )


def load_scenario(path: str) -> Scenario:
    """Load and validate a scenario YAML file from disk."""
    if not os.path.exists(path):
        raise ScenarioError(f"scenario file not found: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        try:
            data = yaml.safe_load(fh)
        except yaml.YAMLError as exc:  # pragma: no cover - passthrough
            raise ScenarioError(f"invalid YAML in {path}: {exc}") from exc
    return parse_scenario(data, source_path=path)
