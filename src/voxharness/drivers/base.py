"""Driver interfaces — the seam the whole harness hangs off.

A voice call, reduced to what a test actually needs: we say a line, and we get
back the agent's reply plus how long it took the agent to start answering.
Every transport (a real phone call, a mock) implements this identically, so
the runner never knows or cares which one it is talking to.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentResponse:
    """What the agent said back, and how fast it started saying it.

    ``latency_ms`` is measured from the moment the user finished speaking to
    the first frame of agent audio. That definition is the whole point of
    testing over telephony — anything measured on a clean datacenter socket is
    not the number that hangs up real callers.
    """

    transcript: str
    latency_ms: float
    audio_available: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


class AgentConnection(ABC):
    """A live conversation with the voice agent under test."""

    @abstractmethod
    def open(self) -> None:
        """Establish the call / session. Idempotent where possible."""

    @abstractmethod
    def send_user_utterance(self, text: str, language: str) -> AgentResponse:
        """Speak one user line to the agent and return its reply."""

    @abstractmethod
    def close(self) -> None:
        """Tear down the call / session. Must be safe to call more than once."""

    # Context-manager sugar so callers can `with connection:` and never leak a
    # live phone call on an exception.
    def __enter__(self) -> "AgentConnection":
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class NaturalnessJudge(ABC):
    """Scores how human vs robotic a single agent reply sounds, 0..100."""

    @abstractmethod
    def score(self, transcript: str, language: str) -> float:
        ...
