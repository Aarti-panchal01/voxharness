"""aiohttp server that Twilio Media Streams connects to during a live call.

Endpoints:
    GET  /health              -> liveness probe (Railway/uptime)
    GET  /results/{call_sid}  -> scorecard JSON (202 while running, 404 if unknown)
    *    /media               -> Twilio Media Streams WebSocket

The WebSocket handler runs the receive loop; a per-call driver task plays each
user turn's audio, stamps end-of-speech, and waits for the agent turn to
complete. The measuring itself lives in :class:`CallSession` — this file is
just the Twilio wire protocol and the async coordination around it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os

from aiohttp import WSMsgType, web

from ..scenario import Scenario, parse_scenario
from ..scorecard import render_json
from .call_session import CallSession, CallSessionConfig

log = logging.getLogger("voxharness.media")

# Where finished scorecards live until the CLI polls them.
RESULTS: dict[str, dict] = {}


def _scenario_from_start(start: dict, request: web.Request) -> Scenario:
    params = start.get("customParameters") or {}
    b64 = params.get("scenario_b64") or request.query.get("scenario_b64")
    if not b64:
        raise ValueError("no scenario_b64 provided via Stream parameter or query string")
    data = json.loads(base64.b64decode(b64))
    return parse_scenario(data)


def _outbound_media(stream_sid: str, ulaw_frame: bytes) -> str:
    return json.dumps(
        {
            "event": "media",
            "streamSid": stream_sid,
            "media": {"payload": base64.b64encode(ulaw_frame).decode("ascii")},
        }
    )


def _mark(stream_sid: str, name: str) -> str:
    return json.dumps({"event": "mark", "streamSid": stream_sid, "mark": {"name": name}})


class _CallContext:
    """Coordinates the receive loop and the turn driver for one call."""

    def __init__(self, ws, stream_sid, call_sid, session, judge):
        self.ws = ws
        self.stream_sid = stream_sid
        self.call_sid = call_sid
        self.session = session
        self.judge = judge
        self.agent_done = asyncio.Event()
        self.stopped = False

    def _now(self) -> float:
        return asyncio.get_event_loop().time()

    def on_inbound(self, ulaw: bytes) -> None:
        if self.session.on_inbound_frame(ulaw, self._now()):
            self.agent_done.set()

    def stop(self) -> None:
        self.stopped = True
        self.agent_done.set()

    async def drive(self) -> None:
        """Play each user turn, then wait for the agent to respond."""
        try:
            while not self.stopped:
                frames = self.session.next_user_frames()
                if frames is None:
                    break
                for frame in frames:
                    if self.stopped:
                        break
                    await self.ws.send_str(_outbound_media(self.stream_sid, frame))
                    await asyncio.sleep(self.session.config.frame_ms / 1000.0)
                await self.ws.send_str(_mark(self.stream_sid, f"turn-{self.session._turn_index}"))
                self.session.on_user_playback_complete(self._now())

                guard = self.session.config.max_wait_ms / 1000.0 + 2.0
                try:
                    await asyncio.wait_for(self.agent_done.wait(), timeout=guard)
                except asyncio.TimeoutError:
                    self.session.force_timeout(self._now())
                self.agent_done.clear()

            result = self.session.build_result(self.judge)
            RESULTS[self.call_sid] = {
                "status": "done",
                "scorecard": json.loads(render_json(result)),
            }
            log.info("call %s scored: %s", self.call_sid, RESULTS[self.call_sid]["scorecard"])
        except Exception as exc:  # noqa: BLE001 - report, never crash the server
            log.exception("driver failed for call %s", self.call_sid)
            RESULTS[self.call_sid] = {"status": "error", "error": str(exc)}


def build_app(*, tts=None, stt=None, judge=None, config=None) -> web.Application:
    """Construct the aiohttp app. Drivers default to the real Sarvam/Groq
    implementations; tests inject fakes."""
    if tts is None or stt is None:
        from ..drivers.sarvam import SarvamSTT, SarvamTTS

        tts = tts or SarvamTTS()
        stt = stt or SarvamSTT()
    if judge is None:
        from ..drivers.groq import GroqNaturalnessJudge

        judge = GroqNaturalnessJudge()

    config = config or CallSessionConfig()

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "voxharness-media"})

    async def results(request: web.Request) -> web.Response:
        call_sid = request.match_info["call_sid"]
        entry = RESULTS.get(call_sid)
        if entry is None:
            return web.json_response({"status": "unknown", "call_sid": call_sid}, status=404)
        if entry.get("status") == "running":
            return web.json_response(entry, status=202)
        return web.json_response(entry)

    async def media(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        ctx: _CallContext | None = None
        driver: asyncio.Task | None = None

        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSING):
                    break
                continue
            data = json.loads(msg.data)
            event = data.get("event")

            if event == "start":
                start = data["start"]
                call_sid = start.get("callSid", "unknown")
                try:
                    scenario = _scenario_from_start(start, request)
                except Exception as exc:  # noqa: BLE001
                    RESULTS[call_sid] = {"status": "error", "error": str(exc)}
                    log.error("call %s rejected: %s", call_sid, exc)
                    await ws.close()
                    return ws
                session = CallSession(scenario, tts, stt, config)
                ctx = _CallContext(ws, start["streamSid"], call_sid, session, judge)
                RESULTS[call_sid] = {"status": "running"}
                driver = asyncio.create_task(ctx.drive())

            elif event == "media" and ctx is not None:
                if data["media"].get("track", "inbound") == "inbound":
                    ctx.on_inbound(base64.b64decode(data["media"]["payload"]))

            elif event == "stop":
                break

        if ctx is not None:
            ctx.stop()
        if driver is not None:
            await driver
        return ws

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/results/{call_sid}", results)
    app.router.add_get("/media", media)  # Twilio Media Streams upgrades via HTTP GET
    return app


def serve(host: str = "0.0.0.0", port: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = port or int(os.environ.get("PORT", "8080"))
    log.info("voxharness media server listening on %s:%s", host, port)
    web.run_app(build_app(), host=host, port=port, print=None)


if __name__ == "__main__":  # pragma: no cover
    serve()
