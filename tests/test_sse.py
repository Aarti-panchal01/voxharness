"""Tests for the live SSE stream (/events) and CORS on /results."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from voxharness.media.server import RESULTS, SUBSCRIBERS, build_app, publish

SCORECARD = {
    "scenario": "x",
    "language": "hindi",
    "overall_passed": True,
    "hard_passed": True,
    "naturalness_passed": True,
    "avg_latency_ms": 900.0,
    "avg_naturalness": 90.0,
    "turns": [],
}


class _T:
    def synthesize(self, *a):
        return b""


class _S:
    def transcribe(self, *a):
        return ""


class _J:
    def score(self, *a):
        return 90.0


def _app():
    return build_app(tts=_T(), stt=_S(), judge=_J(), stream_token=None)


async def _done_replay():
    RESULTS.clear()
    SUBSCRIBERS.clear()
    RESULTS["CAdone"] = {"status": "done", "scorecard": SCORECARD}
    client = TestClient(TestServer(_app()))
    await client.start_server()
    try:
        r = await client.get("/events/CAdone")
        assert r.status == 200
        assert "text/event-stream" in r.headers["Content-Type"]
        body = await r.text()
        assert '"type": "done"' in body
        assert '"overall_passed": true' in body
    finally:
        await client.close()


def test_sse_done_replay():
    asyncio.run(_done_replay())


async def _unknown():
    RESULTS.clear()
    client = TestClient(TestServer(_app()))
    await client.start_server()
    try:
        r = await client.get("/events/nope")
        body = await r.text()
        assert '"type": "unknown"' in body
    finally:
        await client.close()


def test_sse_unknown_call():
    asyncio.run(_unknown())


async def _live():
    RESULTS.clear()
    SUBSCRIBERS.clear()
    RESULTS["CAlive"] = {"status": "running"}
    client = TestClient(TestServer(_app()))
    await client.start_server()
    try:
        r = await client.get("/events/CAlive")

        async def pub():
            await asyncio.sleep(0.25)  # let the handler subscribe
            publish("CAlive", {"type": "user", "index": 0, "text": "namaste"})
            publish("CAlive", {"type": "agent", "index": 0, "text": "haan ji", "latencyMs": 640, "latencyPass": True, "responded": True})
            publish("CAlive", {"type": "done", "passed": True, "scorecard": SCORECARD})

        task = asyncio.create_task(pub())
        body = await r.text()  # resolves when the handler sees 'done' and returns
        await task
        assert '"type": "user"' in body
        assert '"type": "agent"' in body
        assert '"latencyMs": 640' in body
        assert '"type": "done"' in body
    finally:
        await client.close()


def test_sse_live_stream():
    asyncio.run(_live())


async def _cors():
    RESULTS.clear()
    RESULTS["CAx"] = {"status": "done", "scorecard": SCORECARD}
    client = TestClient(TestServer(_app()))
    await client.start_server()
    try:
        r = await client.get("/results/CAx")
        assert r.headers.get("Access-Control-Allow-Origin") == "*"
    finally:
        await client.close()


def test_results_cors_header():
    asyncio.run(_cors())
