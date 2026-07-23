import io
import struct
import wave

from voxharness.media import mulaw
from voxharness.media.call_session import CallSession, CallSessionConfig
from voxharness.scenario import parse_scenario


def _wav(nsamples=160):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(struct.pack("<%dh" % nsamples, *([0] * nsamples)))
    return buf.getvalue()


def _voiced():
    return mulaw.encode(struct.pack("<160h", *([12000] * 160)))


def _silent():
    return bytes([mulaw.SILENCE_BYTE]) * 160


class FakeTTS:
    def synthesize(self, text, language):
        return _wav()


class FakeSTT:
    def __init__(self, transcripts):
        self.transcripts = list(transcripts)
        self.i = 0

    def transcribe(self, wav_bytes, language):
        t = self.transcripts[min(self.i, len(self.transcripts) - 1)]
        self.i += 1
        return t


class FakeJudge:
    def score(self, transcript, language):
        return 88.0


def _scenario(n_turns=2, budget=1400):
    return parse_scenario(
        {
            "name": "sm",
            "language": "hindi",
            "turns": [
                {"speak": f"line {i}", "expect_response_within_ms": budget, "expect_no_repetition": True}
                for i in range(n_turns)
            ],
        }
    )


def _drive_turn(session, *, t_user_end, silent_before, config):
    """Simulate one agent turn: silence, then voice, then trailing silence.
    Timestamps advance by frame_ms so latency is deterministic."""
    session.on_user_playback_complete(t_user_end)
    t = t_user_end
    step = config.frame_ms / 1000.0
    # leading silence while the agent 'thinks'
    for _ in range(silent_before):
        t += step
        assert session.on_inbound_frame(_silent(), t) is False
    # first voiced frame -> stamps latency
    t += step
    session.on_inbound_frame(_voiced(), t)
    # a couple more voiced frames
    for _ in range(2):
        t += step
        session.on_inbound_frame(_voiced(), t)
    # trailing silence until the turn ends
    done = False
    guard = 0
    while not done and guard < 100:
        t += step
        done = session.on_inbound_frame(_silent(), t)
        guard += 1
    assert done
    return t


def test_latency_is_measured_from_first_voiced_frame():
    config = CallSessionConfig(silence_ms=60, max_wait_ms=8000, frame_ms=20)
    session = CallSession(_scenario(1), FakeTTS(), FakeSTT(["haan ji bataiye"]), config)

    frames = session.next_user_frames()
    assert frames is not None and len(frames) >= 1

    # 5 silent frames (100ms) then voice -> latency should be ~120ms
    _drive_turn(session, t_user_end=0.0, silent_before=5, config=config)

    result = session.build_result(FakeJudge())
    assert len(result.turns) == 1
    lat = result.turns[0].latency.latency_ms
    assert 100 <= lat <= 140  # 6th frame at 120ms
    assert result.turns[0].latency.passed
    assert result.turns[0].agent_transcript == "haan ji bataiye"


def test_two_turns_distinct_replies_pass():
    config = CallSessionConfig(silence_ms=60, max_wait_ms=8000, frame_ms=20)
    session = CallSession(
        _scenario(2), FakeTTS(), FakeSTT(["namaste, bataiye", "theek hai, dhanyavaad"]), config
    )
    t = 0.0
    for _ in range(2):
        assert session.next_user_frames() is not None
        t = _drive_turn(session, t_user_end=t + 1.0, silent_before=3, config=config)
    assert session.next_user_frames() is None
    assert session.done

    result = session.build_result(FakeJudge())
    assert result.hard_passed
    assert not result.repetition.has_repetition


def test_repeated_reply_is_flagged():
    config = CallSessionConfig(silence_ms=60, max_wait_ms=8000, frame_ms=20)
    same = "aapka naam kya hai"
    session = CallSession(_scenario(2), FakeTTS(), FakeSTT([same, same]), config)
    t = 0.0
    for _ in range(2):
        session.next_user_frames()
        t = _drive_turn(session, t_user_end=t + 1.0, silent_before=2, config=config)
    session.next_user_frames()

    result = session.build_result(FakeJudge())
    assert result.repetition.has_repetition
    assert result.turns[1].repeated_with == 0
    assert not result.turns[1].repetition_passed


def test_no_response_times_out_and_fails_latency():
    config = CallSessionConfig(silence_ms=60, max_wait_ms=200, frame_ms=20)
    session = CallSession(_scenario(1), FakeTTS(), FakeSTT(["never used"]), config)
    session.next_user_frames()
    session.on_user_playback_complete(0.0)

    # only silence; after max_wait_ms (200ms) the turn resolves as no-response
    done = False
    t = 0.0
    for _ in range(20):
        t += config.frame_ms / 1000.0
        done = session.on_inbound_frame(_silent(), t)
        if done:
            break
    assert done

    result = session.build_result(FakeJudge())
    assert not result.turns[0].latency.passed
    assert result.turns[0].agent_transcript == "(no response)"
