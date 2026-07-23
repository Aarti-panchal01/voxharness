"""Repetition metric.

A voice agent that asks the same question twice in one call is a bug callers
notice immediately ("I already told you my name"). We detect it by comparing
each agent reply against every earlier reply with a normalized similarity
ratio; anything at or above the threshold is flagged as a repeat.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def normalize(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace — so that
    'Aapka naam?' and 'aapka naam' compare as equal."""
    text = text.lower().strip()
    text = _PUNCT.sub(" ", text)
    return _WS.sub(" ", text).strip()


def similarity(a: str, b: str) -> float:
    """0..1 similarity between two normalized strings."""
    na, nb = normalize(a), normalize(b)
    if not na and not nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


@dataclass
class RepetitionHit:
    turn_index: int
    earlier_turn_index: int
    ratio: float
    text: str


@dataclass
class RepetitionResult:
    threshold: float
    hits: list[RepetitionHit] = field(default_factory=list)

    @property
    def has_repetition(self) -> bool:
        return bool(self.hits)


def detect_repetition(transcripts: list[str], threshold: float = 0.85) -> RepetitionResult:
    """Flag any agent reply that closely repeats an earlier one.

    Returns the first earlier turn each repeat matches, so the scorecard can
    point at exactly which turn was echoed.
    """
    result = RepetitionResult(threshold=threshold)
    for i in range(1, len(transcripts)):
        for j in range(i):
            ratio = similarity(transcripts[i], transcripts[j])
            if ratio >= threshold:
                result.hits.append(
                    RepetitionHit(
                        turn_index=i,
                        earlier_turn_index=j,
                        ratio=ratio,
                        text=transcripts[i],
                    )
                )
                break  # one hit per turn is enough to fail it
    return result
