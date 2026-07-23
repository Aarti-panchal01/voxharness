"""Deterministic in-memory drivers.

These let the entire harness run with no phone, no keys, no network — which is
exactly what CI needs. They are deterministic (a stable hash, never
``random``) so a scenario that passes locally passes identically on a CI
runner, and tests can force a specific failure on demand.
"""

from __future__ import annotations

import hashlib

from .base import AgentConnection, AgentResponse, NaturalnessJudge

# Small pools of natural, non-repeating agent replies, per language, so a mock
# run reads sensibly in the scenario's language (an English scenario should not
# come back in Hindi). Cycling distinct lines keeps the default mock from
# tripping the repetition check — tests opt into repetition via ``force_repeat``.
_REPLIES_BY_LANGUAGE = {
    "hindi": [
        "Namaste! Main aapki kaise madad kar sakti hoon?",
        "Zaroor, main aapka account detail dekh rahi hoon.",
        "Theek hai, iske liye mujhe aapse ek OTP verify karna hoga.",
        "Aapka request note kar liya gaya hai, dhanyavaad.",
        "Kya main aapke liye aur kuchh kar sakti hoon?",
    ],
    "english": [
        "Hello! How can I help you today?",
        "Sure, let me pull up your account details.",
        "Okay, I'll need to verify a one-time code for that.",
        "Your request has been noted, thank you.",
        "Is there anything else I can help you with?",
    ],
}
_DEFAULT_REPLIES = _REPLIES_BY_LANGUAGE["hindi"]

_ROBOTIC_REPLY = "PRESS 1 FOR ACCOUNT. PRESS 2 TO EXIT. INVALID INPUT. PLEASE HOLD."


def _stable_int(text: str) -> int:
    """A hash that does not move between processes (unlike ``hash()``)."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


class MockAgentConnection(AgentConnection):
    """A fake voice agent with knobs to simulate good and bad behaviour."""

    def __init__(
        self,
        *,
        base_latency_ms: int = 650,
        latency_spread_ms: int = 350,
        force_latency_ms: int | None = None,
        force_repeat: bool = False,
        robotic: bool = False,
        replies: list[str] | None = None,
    ) -> None:
        self.base_latency_ms = base_latency_ms
        self.latency_spread_ms = latency_spread_ms
        self.force_latency_ms = force_latency_ms
        self.force_repeat = force_repeat
        self.robotic = robotic
        # None -> pick a pool matching the scenario language at call time.
        self._explicit_replies = replies
        self._turn = 0
        self._opened = False

    def _pool(self, language: str) -> list[str]:
        if self._explicit_replies:
            return self._explicit_replies
        return _REPLIES_BY_LANGUAGE.get(language.lower(), _DEFAULT_REPLIES)

    def open(self) -> None:
        self._opened = True

    def close(self) -> None:
        self._opened = False

    def send_user_utterance(self, text: str, language: str) -> AgentResponse:
        if not self._opened:
            raise RuntimeError("connection not open; call open() first")

        pool = self._pool(language)
        if self.robotic:
            reply = _ROBOTIC_REPLY
        elif self.force_repeat:
            reply = pool[0]
        else:
            reply = pool[self._turn % len(pool)]

        if self.force_latency_ms is not None:
            latency = float(self.force_latency_ms)
        else:
            latency = float(
                self.base_latency_ms + (_stable_int(text) % max(1, self.latency_spread_ms))
            )

        self._turn += 1
        return AgentResponse(
            transcript=reply,
            latency_ms=latency,
            audio_available=False,
            raw={"driver": "mock", "language": language},
        )


class MockNaturalnessJudge(NaturalnessJudge):
    """Deterministic naturalness score, no LLM required.

    Rewards conversational replies, punishes IVR-style robotic text. The real
    :class:`~voxharness.drivers.groq.GroqNaturalnessJudge` produces a nuanced
    score; this one just needs to be stable and directionally correct so CI
    and tests are reproducible.
    """

    ROBOTIC_MARKERS = ("press ", "invalid input", "please hold", "for account", "to exit")

    def score(self, transcript: str, language: str) -> float:
        lowered = transcript.lower()
        if any(marker in lowered for marker in self.ROBOTIC_MARKERS):
            return 40.0
        # Very short, terminal-sounding replies read slightly less natural.
        if len(transcript.split()) <= 2:
            return 72.0
        return 92.0
