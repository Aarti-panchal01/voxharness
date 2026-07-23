"""End-to-end server test for the Dial Self-Hosted Audio Protocol path: a fake
Dial client drives a full call over a real WebSocket to the real server, with
fake STT/TTS/judge. Mirrors test_media_server.py but speaks Dial's framing
(type-tagged frames, top-level base64 payload, call_id in the URL path)."""

import asyncio
import base64
import json
import struct

from aiohttp.test_utils import TestClient, TestServer

from voxharness.media import mulaw
from voxharness.media.call_session import CallSessionConfig
from voxharness.media.server import RESULTS, build_app


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _voiced() -> bytes:
    return mulaw.encode(struct.pack("<160h", *([12000] * 160)))


def _silent() -> bytes:
    return bytes([mulaw.SILENCE_BYTE]) * 160


class FakeTTS:
    def synthesize(self, text, language):
        import io
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(struct.pack("<160h", *([0] * 160)))
        return buf.getvalue()


class FakeSTT:
    def transcribe(self, wav_bytes, language):
        return "theek hai, main aapki madad kar sakti hoon"


class FakeJudge:
    def score(self, transcript, language):
        return 88.0


async def _media(ws, payload: bytes, seq: int):
    # Dial inbound frame: top-level base64 payload + incrementing seq.
    await ws.send_str(json.dumps({"type": "media", "payload": _b64(payload), "seq": seq}))


async def _run_full_call():
    RESULTS.clear()
    config = CallSessionConfig(silence_ms=60, max_wait_ms=3000, frame_ms=20)
    app = build_app(tts=FakeTTS(), stt=FakeSTT(), judge=FakeJudge(), config=config)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        scenario = {
            "name": "dial-itest",
            "language": "hindi",
            "turns": [
                {"speak": "namaste", "expect_response_within_ms": 100000, "expect_no_repetition": True}
            ],
        }
        b64 = _b64(json.dumps(scenario).encode("utf-8"))

        # Dial keys the socket by the call_id in the URL path; the scenario rides
        # as a ?scenario_b64= query on the configured URL.
        ws = await client.ws_connect(f"/dial/media/DIALCALL1?scenario_b64={b64}")

        async def drain():
            try:
                async for _ in ws:
                    pass
            except Exception:
                pass

        drain_task = asyncio.create_task(drain())

        # Dial's start frame is "call_connected" (no streamSid, no customParameters).
        await ws.send_str(json.dumps({"type": "call_connected", "metadata": {}}))
        # let the server play its TTS frame and reach the listening state
        await asyncio.sleep(0.25)
        seq = 0
        for _ in range(3):
            seq += 1
            await _media(ws, _silent(), seq)
        for _ in range(5):
            seq += 1
            await _media(ws, _voiced(), seq)
        for _ in range(5):
            seq += 1
            await _media(ws, _silent(), seq)

        # a ping_pong must be echoed and must not disturb the call
        await ws.send_str(json.dumps({"type": "ping_pong"}))

        for _ in range(60):
            await asyncio.sleep(0.1)
            if RESULTS.get("DIALCALL1", {}).get("status") == "done":
                break

        await ws.send_str(json.dumps({"type": "call_ended"}))
        await ws.close()
        drain_task.cancel()

        entry = RESULTS.get("DIALCALL1")
        assert entry is not None and entry["status"] == "done", entry
        sc = entry["scorecard"]
        assert sc["scenario"] == "dial-itest"
        assert len(sc["turns"]) == 1
        assert "madad" in sc["turns"][0]["agent_transcript"]
        assert sc["turns"][0]["latency_ms"] >= 0
        assert sc["overall_passed"] is True

        rr = await client.get("/results/DIALCALL1")
        assert rr.status == 200
    finally:
        await client.close()


def test_dial_media_server_end_to_end():
    asyncio.run(_run_full_call())


async def _run_scenario_via_metadata():
    """Scenario delivered in the call_connected metadata (no query string)."""
    RESULTS.clear()
    config = CallSessionConfig(silence_ms=60, max_wait_ms=3000, frame_ms=20)
    app = build_app(tts=FakeTTS(), stt=FakeSTT(), judge=FakeJudge(), config=config)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        scenario = {
            "name": "dial-meta",
            "language": "hindi",
            "turns": [
                {"speak": "namaste", "expect_response_within_ms": 100000, "expect_no_repetition": True}
            ],
        }
        b64 = _b64(json.dumps(scenario).encode("utf-8"))
        ws = await client.ws_connect("/dial/media/DIALCALL2")

        async def drain():
            try:
                async for _ in ws:
                    pass
            except Exception:
                pass

        drain_task = asyncio.create_task(drain())
        await ws.send_str(json.dumps({"type": "call_connected", "metadata": {"scenario_b64": b64}}))
        await asyncio.sleep(0.25)
        seq = 0
        for _ in range(3):
            seq += 1
            await _media(ws, _silent(), seq)
        for _ in range(5):
            seq += 1
            await _media(ws, _voiced(), seq)
        for _ in range(5):
            seq += 1
            await _media(ws, _silent(), seq)

        for _ in range(60):
            await asyncio.sleep(0.1)
            if RESULTS.get("DIALCALL2", {}).get("status") == "done":
                break

        await ws.close()
        drain_task.cancel()

        entry = RESULTS.get("DIALCALL2")
        assert entry is not None and entry["status"] == "done", entry
        assert entry["scorecard"]["scenario"] == "dial-meta"
    finally:
        await client.close()


def test_dial_scenario_from_metadata():
    asyncio.run(_run_scenario_via_metadata())
