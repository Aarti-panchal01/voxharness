"""End-to-end server test: a fake Twilio client drives a full call over a real
WebSocket to the real server, with fake STT/TTS/judge. Proves the media plane
works without needing a phone or any credentials."""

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


async def _media(ws, payload: bytes):
    await ws.send_str(
        json.dumps({"event": "media", "media": {"track": "inbound", "payload": _b64(payload)}})
    )


async def _run_full_call():
    RESULTS.clear()
    config = CallSessionConfig(silence_ms=60, max_wait_ms=3000, frame_ms=20)
    app = build_app(tts=FakeTTS(), stt=FakeSTT(), judge=FakeJudge(), config=config)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        health = await client.get("/health")
        assert health.status == 200
        assert (await health.json())["status"] == "ok"

        scenario = {
            "name": "itest",
            "language": "hindi",
            "turns": [
                {"speak": "namaste", "expect_response_within_ms": 100000, "expect_no_repetition": True}
            ],
        }
        b64 = _b64(json.dumps(scenario).encode("utf-8"))

        ws = await client.ws_connect("/media")

        async def drain():
            try:
                async for _ in ws:
                    pass
            except Exception:
                pass

        drain_task = asyncio.create_task(drain())

        await ws.send_str(
            json.dumps(
                {
                    "event": "start",
                    "start": {
                        "streamSid": "MZ1",
                        "callSid": "CA1",
                        "customParameters": {"scenario_b64": b64},
                    },
                }
            )
        )
        # let the server play its TTS frame and reach the listening state
        await asyncio.sleep(0.25)
        for _ in range(3):
            await _media(ws, _silent())
        for _ in range(5):
            await _media(ws, _voiced())
        for _ in range(5):
            await _media(ws, _silent())

        # wait for scoring
        for _ in range(60):
            await asyncio.sleep(0.1)
            if RESULTS.get("CA1", {}).get("status") == "done":
                break

        await ws.send_str(json.dumps({"event": "stop"}))
        await ws.close()
        drain_task.cancel()

        entry = RESULTS.get("CA1")
        assert entry is not None and entry["status"] == "done", entry
        sc = entry["scorecard"]
        assert sc["scenario"] == "itest"
        assert len(sc["turns"]) == 1
        assert "madad" in sc["turns"][0]["agent_transcript"]
        assert sc["turns"][0]["latency_ms"] >= 0
        assert sc["overall_passed"] is True

        rr = await client.get("/results/CA1")
        assert rr.status == 200
    finally:
        await client.close()


def test_media_server_end_to_end():
    asyncio.run(_run_full_call())


async def _run_unknown():
    app = build_app(tts=FakeTTS(), stt=FakeSTT(), judge=FakeJudge())
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        r = await client.get("/results/DOES-NOT-EXIST")
        assert r.status == 404
    finally:
        await client.close()


def test_results_unknown_call_404():
    asyncio.run(_run_unknown())
