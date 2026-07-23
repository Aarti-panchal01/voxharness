"""Regression tests for the review/QA hardening pass:
scenario caps, greeting listen, consecutive-voiced onset, zero-turn failure,
media-server auth, pure-JSON stdout, and language-matched mock replies."""

import asyncio
import io
import json
import os
import struct
import wave

import pytest

from voxharness.media import mulaw
from voxharness.media.call_session import CallSession, CallSessionConfig
from voxharness.runner import RunResult
from voxharness.scenario import MAX_TURNS, ScenarioError, parse_scenario
from voxharness.scorecard import exit_code, passed_overall

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")


# ---------- fakes ----------

def _wav():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(struct.pack("<160h", *([0] * 160)))
    return buf.getvalue()


def _voiced():
    return mulaw.encode(struct.pack("<160h", *([12000] * 160)))


def _silent():
    return bytes([mulaw.SILENCE_BYTE]) * 160


class FakeTTS:
    def synthesize(self, text, language):
        return _wav()


class FakeSTT:
    def __init__(self, text="haan ji bataiye"):
        self.text = text

    def transcribe(self, wav_bytes, language):
        return self.text


class FakeJudge:
    def score(self, transcript, language):
        return 88.0


def _scn(**extra):
    base = {"name": "x", "language": "hindi", "turns": [{"speak": "a", "expect_response_within_ms": 1400}]}
    base.update(extra)
    return parse_scenario(base)


# ---------- scenario caps ----------

def test_turn_count_cap_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario(
            {"name": "x", "language": "english", "turns": [{"speak": "hi"}] * (MAX_TURNS + 1)}
        )


def test_turn_count_at_cap_ok():
    s = parse_scenario({"name": "x", "language": "english", "turns": [{"speak": "hi"}] * MAX_TURNS})
    assert len(s.turns) == MAX_TURNS


def test_speak_length_cap_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario({"name": "x", "language": "english", "turns": [{"speak": "a" * 3000}]})


def test_wait_for_greeting_field():
    assert _scn(wait_for_greeting=True).wait_for_greeting is True
    assert _scn().wait_for_greeting is False
    with pytest.raises(ScenarioError):
        parse_scenario(
            {"name": "x", "language": "english", "wait_for_greeting": "yes", "turns": [{"speak": "hi"}]}
        )


# ---------- zero-turn is a failure, not a pass ----------

def test_zero_turn_run_fails():
    r = RunResult(scenario=_scn())  # no turns measured (dropped call)
    assert r.hard_passed is False
    assert passed_overall(r) is False
    assert exit_code(r) == 1


# ---------- consecutive-voiced onset (echo / noise rejection) ----------

def test_single_frame_blips_do_not_count_as_agent_onset():
    cfg = CallSessionConfig(silence_ms=60, max_wait_ms=200, frame_ms=20, min_voiced_frames=3)
    s = CallSession(_scn(), FakeTTS(), FakeSTT(), cfg)
    s.next_user_frames()
    s.on_user_playback_complete(0.0)
    # alternate voiced/silent: never 3 consecutive voiced -> no real onset
    t = 0.0
    done = False
    for f in ([_voiced(), _silent()] * 12):
        t += 0.02
        done = s.on_inbound_frame(f, t)
        if done:
            break
    assert done  # resolved via max_wait, not a fake onset
    r = s.build_result(FakeJudge())
    assert r.turns[0].agent_transcript == "(no response)"
    assert not r.turns[0].latency.passed


def test_sustained_voice_stamps_latency_at_first_frame_of_run():
    cfg = CallSessionConfig(silence_ms=60, max_wait_ms=8000, frame_ms=20, min_voiced_frames=3)
    s = CallSession(_scn(), FakeTTS(), FakeSTT(), cfg)
    s.next_user_frames()
    s.on_user_playback_complete(0.0)
    t = 0.0
    # 4 silent (thinking), then a sustained voiced run
    for _ in range(4):
        t += 0.02
        s.on_inbound_frame(_silent(), t)
    first_voiced_t = t + 0.02
    for _ in range(3):
        t += 0.02
        s.on_inbound_frame(_voiced(), t)
    done = False
    while not done:
        t += 0.02
        done = s.on_inbound_frame(_silent(), t)
    r = s.build_result(FakeJudge())
    # latency measured from the FIRST frame of the run (~100ms), not the 3rd
    assert abs(r.turns[0].latency.latency_ms - first_voiced_t * 1000) < 1.0
    assert r.turns[0].latency.passed


# ---------- greeting listen ----------

def test_greeting_is_heard_and_not_scored_as_a_turn():
    cfg = CallSessionConfig(silence_ms=60, max_wait_ms=8000, frame_ms=20, min_voiced_frames=3)
    s = CallSession(_scn(wait_for_greeting=True), FakeTTS(), FakeSTT("hello caller"), cfg)
    assert s.wait_for_greeting

    # greeting phase: agent speaks, then goes quiet
    s.begin_greeting_listen(0.0)
    t = 0.0
    for _ in range(3):
        t += 0.02
        s.on_inbound_frame(_voiced(), t)
    done = False
    while not done:
        t += 0.02
        done = s.on_inbound_frame(_silent(), t)
    assert len(s.build_result(FakeJudge()).turns) == 0  # greeting is not a turn

    # now the real turn 0
    s.next_user_frames()
    s.on_user_playback_complete(t)
    for _ in range(3):
        t += 0.02
        s.on_inbound_frame(_voiced(), t)
    d = False
    while not d:
        t += 0.02
        d = s.on_inbound_frame(_silent(), t)
    r = s.build_result(FakeJudge())
    assert len(r.turns) == 1
    assert r.turns[0].agent_transcript == "hello caller"


# ---------- media server auth ----------

async def _auth_checks():
    from aiohttp.test_utils import TestClient, TestServer

    from voxharness.media.server import build_app

    app = build_app(tts=FakeTTS(), stt=FakeSTT(), judge=FakeJudge(), stream_token="s3cret")
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (await client.get("/health")).status == 200            # health always open
        assert (await client.get("/results/x")).status == 403          # no token
        assert (await client.get("/results/x?token=wrong")).status == 403
        assert (await client.get("/results/x?token=s3cret")).status == 404  # authed, unknown
        # /media accepts the upgrade with a clean URL (Twilio-friendly); the
        # token is validated from the Stream <Parameter> in the 'start' event,
        # not the URL. A plain GET without WS headers is a 400.
        assert (await client.get("/media")).status == 400
    finally:
        await client.close()


def test_media_server_requires_token_when_set():
    asyncio.run(_auth_checks())


async def _inbound_twiml_checks():
    from aiohttp.test_utils import TestClient, TestServer

    from voxharness.media.server import build_app

    app = build_app(tts=FakeTTS(), stt=FakeSTT(), judge=FakeJudge(), stream_token="s3cret")
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        r = await client.get("/twiml/inbound")
        assert r.status == 200
        assert "text/xml" in r.headers["Content-Type"]
        body = await r.text()
        assert "<Connect><Stream" in body and "/media" in body
        assert 'name="scenario_b64"' in body
        assert 'name="token"' in body  # token as a Parameter...
        assert "?token=" not in body   # ...never in the URL query
    finally:
        await client.close()


def test_inbound_twiml_bridges_to_media():
    asyncio.run(_inbound_twiml_checks())


# ---------- CLI --json stdout purity ----------

def test_json_stdout_has_no_banner(capsys):
    from voxharness.cli import main

    code = main(
        ["dial", "--scenario", os.path.join(EXAMPLES, "english-smoke.yaml"), "--mock", "--json"]
    )
    out = capsys.readouterr().out
    assert code == 0
    payload = json.loads(out)  # must parse directly — no banner contaminating stdout
    assert payload["scenario"] == "english-smoke"


# ---------- mock replies match scenario language ----------

def test_mock_replies_match_language():
    from voxharness.drivers.mock import MockAgentConnection

    en = MockAgentConnection()
    en.open()
    assert any(w in en.send_user_utterance("hi", "english").transcript for w in ("Hello", "help", "account", "code"))

    hi = MockAgentConnection()
    hi.open()
    assert any(w in hi.send_user_utterance("x", "hindi").transcript for w in ("Namaste", "aapki", "account"))
