"""Per-call turn state machine.

This is the brain of --real mode, and it is deliberately synchronous and
transport-free: you feed it inbound audio frames with their arrival
timestamps and tell it when your outbound audio finished playing, and it
measures real time-to-first-token, collects the agent's reply for
transcription, and drives to the next turn. The async WebSocket server is a
thin shell around it. Because the logic is pure, it is exercised end to end by
unit tests with synthetic frames — no phone required.

Turn lifecycle:
    next_user_frames()          -> synthesize the user line, hand frames to the server to play
    on_user_playback_complete(t)-> stamp end-of-user-speech; start listening
    on_inbound_frame(ulaw, t)   -> VAD; first voiced frame stamps latency; silence ends the turn
    (repeat)
    build_result(judge)         -> a RunResult the scorecard renders
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Protocol

from ..metrics.latency import LatencyResult, evaluate_latency
from ..metrics.naturalness import evaluate_naturalness
from ..metrics.repetition import detect_repetition
from ..runner import RunResult, TurnResult
from ..scenario import Scenario
from .audio import ulaw_to_wav8k, wav_to_ulaw_frames
from .vad import DEFAULT_RMS_THRESHOLD, is_voiced


class TTS(Protocol):
    def synthesize(self, text: str, language: str) -> bytes:  # returns WAV bytes
        ...


class STT(Protocol):
    def transcribe(self, wav_bytes: bytes, language: str) -> str:
        ...


class NaturalnessJudge(Protocol):
    def score(self, transcript: str, language: str) -> float:
        ...


class _State(Enum):
    IDLE = auto()
    PLAYING_USER = auto()
    WAITING_AGENT = auto()
    COLLECTING_AGENT = auto()
    DONE = auto()


@dataclass
class TurnMeasurement:
    index: int
    user_text: str
    agent_transcript: str
    latency_ms: float
    budget_ms: int
    responded: bool
    expect_no_repetition: bool


@dataclass
class CallSessionConfig:
    silence_ms: int = 700       # trailing silence that ends the agent's turn
    max_wait_ms: int = 8000     # give up waiting for the agent to start
    frame_ms: int = 20          # duration one Twilio media frame represents
    vad_threshold: float = DEFAULT_RMS_THRESHOLD


@dataclass
class CallSession:
    scenario: Scenario
    tts: TTS
    stt: STT
    config: CallSessionConfig = field(default_factory=CallSessionConfig)

    def __post_init__(self) -> None:
        self._state = _State.IDLE
        self._turn_index = -1
        self._measurements: list[TurnMeasurement] = []
        self._t_user_end: float | None = None
        self._latency_ms: float | None = None
        self._buffer = bytearray()
        self._silence_run_ms = 0
        self._heard_voice = False

    # --- driving the call --------------------------------------------------

    @property
    def done(self) -> bool:
        return self._state is _State.DONE

    def next_user_frames(self) -> list[bytes] | None:
        """Advance to the next user turn and return its audio as mu-law frames,
        or None when the scenario is finished."""
        self._turn_index += 1
        if self._turn_index >= len(self.scenario.turns):
            self._state = _State.DONE
            return None
        turn = self.scenario.turns[self._turn_index]
        wav = self.tts.synthesize(turn.speak, self.scenario.language)
        self._state = _State.PLAYING_USER
        return wav_to_ulaw_frames(wav)

    def on_user_playback_complete(self, t: float) -> None:
        """Server calls this the instant our audio finished playing."""
        self._t_user_end = t
        self._latency_ms = None
        self._buffer.clear()
        self._silence_run_ms = 0
        self._heard_voice = False
        self._state = _State.WAITING_AGENT

    def on_inbound_frame(self, ulaw: bytes, t: float) -> bool:
        """Feed one inbound (agent) frame. Returns True when the agent's turn
        is complete and the server should move to the next user turn."""
        if self._state not in (_State.WAITING_AGENT, _State.COLLECTING_AGENT):
            return False
        voiced = is_voiced(ulaw, self.config.vad_threshold)

        if self._state is _State.WAITING_AGENT:
            if voiced:
                # First agent audio: this is the latency we came to measure.
                self._latency_ms = (t - self._t_user_end) * 1000.0
                self._heard_voice = True
                self._buffer += ulaw
                self._silence_run_ms = 0
                self._state = _State.COLLECTING_AGENT
            elif (t - self._t_user_end) * 1000.0 >= self.config.max_wait_ms:
                self._record_no_response()
                return True
            return False

        # COLLECTING_AGENT: accumulate until a run of trailing silence.
        self._buffer += ulaw
        if voiced:
            self._silence_run_ms = 0
        else:
            self._silence_run_ms += self.config.frame_ms
            if self._silence_run_ms >= self.config.silence_ms:
                self._finish_turn()
                return True
        return False

    def force_timeout(self, t: float) -> None:
        """Driver safety net: no frames arrived at all within the guard window."""
        if self._state in (_State.WAITING_AGENT, _State.COLLECTING_AGENT):
            if self._heard_voice:
                self._finish_turn()
            else:
                self._record_no_response()

    # --- internal bookkeeping ---------------------------------------------

    def _current_turn(self):
        return self.scenario.turns[self._turn_index]

    def _record_no_response(self) -> None:
        turn = self._current_turn()
        budget = self.scenario.budget_for(turn)
        self._measurements.append(
            TurnMeasurement(
                index=self._turn_index,
                user_text=turn.speak,
                agent_transcript="",
                latency_ms=float(self.config.max_wait_ms),
                budget_ms=budget,
                responded=False,
                expect_no_repetition=turn.expect_no_repetition,
            )
        )
        # Turn settled. Go idle so trailing frames are ignored until the server
        # starts the next user turn.
        self._state = _State.IDLE

    def _finish_turn(self) -> None:
        turn = self._current_turn()
        budget = self.scenario.budget_for(turn)
        transcript = self.stt.transcribe(ulaw_to_wav8k(bytes(self._buffer)), self.scenario.language)
        self._measurements.append(
            TurnMeasurement(
                index=self._turn_index,
                user_text=turn.speak,
                agent_transcript=transcript.strip(),
                latency_ms=self._latency_ms if self._latency_ms is not None else float(budget),
                budget_ms=budget,
                responded=True,
                expect_no_repetition=turn.expect_no_repetition,
            )
        )
        # Turn settled. Go idle so trailing frames don't re-record this turn.
        self._state = _State.IDLE

    # --- results -----------------------------------------------------------

    def build_result(self, judge: NaturalnessJudge) -> RunResult:
        transcripts = [m.agent_transcript for m in self._measurements]
        repetition = detect_repetition(transcripts, self.scenario.repetition_threshold)
        echoed = {hit.turn_index: hit.earlier_turn_index for hit in repetition.hits}

        result = RunResult(scenario=self.scenario, repetition=repetition)
        for m in self._measurements:
            if m.responded:
                latency = evaluate_latency(m.latency_ms, m.budget_ms)
            else:
                # No response is always a latency failure, whatever the budget.
                latency = LatencyResult(latency_ms=m.latency_ms, budget_ms=m.budget_ms, passed=False)
            score = judge.score(m.agent_transcript, self.scenario.language) if m.agent_transcript else 0.0
            naturalness = evaluate_naturalness(score, self.scenario.naturalness_min)
            result.turns.append(
                TurnResult(
                    index=m.index,
                    user_text=m.user_text,
                    agent_transcript=m.agent_transcript or "(no response)",
                    latency=latency,
                    naturalness=naturalness,
                    expect_no_repetition=m.expect_no_repetition,
                    repeated_with=echoed.get(m.index),
                )
            )
        return result
