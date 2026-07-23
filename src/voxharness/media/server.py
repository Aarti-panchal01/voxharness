"""aiohttp server that Twilio Media Streams connects to during a live call.

Endpoints:
    GET  /health              -> liveness probe (Render/uptime)
    GET  /results/{call_sid}  -> scorecard JSON (202 while running, 404 if unknown)
    GET  /media               -> Twilio Media Streams WebSocket (HTTP upgrade)

Auth: if ``VOXHARNESS_STREAM_TOKEN`` is set, ``/media`` and ``/results`` require
a matching ``?token=`` query param (Twilio carries it in the Stream URL). Set it
on any public deployment — an open ``/media`` lets anyone spend your Sarvam/Groq
credits, and an open ``/results`` leaks call transcripts.

The WebSocket handler runs the receive loop; a per-call driver task plays each
user turn's audio, stamps end-of-speech, and waits for the agent turn. The
measuring lives in :class:`CallSession`; this file is the Twilio wire protocol,
auth, and async coordination around it.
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

# Finished/in-flight scorecards until the CLI polls them. Bounded (see _store).
RESULTS: dict[str, dict] = {}
MAX_RESULTS = 500
MAX_WS_MSG_BYTES = 65536  # a Twilio media frame is ~1KB; anything huge is abuse


def _store(call_sid: str, entry: dict) -> None:
    """Record a result, evicting the oldest so the store can't grow unbounded."""
    RESULTS[call_sid] = entry
    while len(RESULTS) > MAX_RESULTS:
        RESULTS.pop(next(iter(RESULTS)))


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
        return asyncio.get_running_loop().time()

    def on_inbound(self, ulaw: bytes) -> None:
        if self.session.on_inbound_frame(ulaw, self._now()):
            self.agent_done.set()

    def stop(self) -> None:
        self.stopped = True
        self.agent_done.set()

    async def _await_agent(self) -> None:
        guard = self.session.config.max_wait_ms / 1000.0 + 2.0
        try:
            await asyncio.wait_for(self.agent_done.wait(), timeout=guard)
        except asyncio.TimeoutError:
            self.session.force_timeout(self._now())
        self.agent_done.clear()

    async def _play(self, frames) -> None:
        # Pace against a monotonic deadline (not sleep-after-work) so playback
        # tracks 8 kHz real-time and Twilio's buffer doesn't underrun.
        loop = asyncio.get_running_loop()
        next_t = loop.time()
        step = self.session.config.frame_ms / 1000.0
        for frame in frames:
            if self.stopped:
                return
            await self.ws.send_str(_outbound_media(self.stream_sid, frame))
            next_t += step
            delay = next_t - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        await self.ws.send_str(_mark(self.stream_sid, f"turn-{self.session._turn_index}"))

    async def drive(self) -> None:
        """Optionally hear the agent's greeting, then play each user turn and
        wait for the agent to respond."""
        try:
            if self.session.wait_for_greeting and not self.stopped:
                self.session.begin_greeting_listen(self._now())
                await self._await_agent()

            while not self.stopped:
                # TTS is a blocking network call; keep it off the event loop.
                frames = await asyncio.to_thread(self.session.next_user_frames)
                if frames is None:
                    break
                await self._play(frames)
                self.session.on_user_playback_complete(self._now())
                await self._await_agent()

            result = await asyncio.to_thread(self.session.build_result, self.judge)
            if not result.turns:
                _store(
                    self.call_sid,
                    {"status": "error", "error": "call ended before any turn completed"},
                )
            else:
                _store(self.call_sid, {"status": "done", "scorecard": json.loads(render_json(result))})
                log.info("call %s scored", self.call_sid)
        except Exception as exc:  # noqa: BLE001 - report, never crash the server
            log.exception("driver failed for call %s", self.call_sid)
            _store(self.call_sid, {"status": "error", "error": str(exc)})


def build_app(*, tts=None, stt=None, judge=None, config=None, stream_token=None) -> web.Application:
    """Construct the aiohttp app. Drivers default to the real Sarvam/Groq
    implementations; tests inject fakes. ``stream_token`` defaults to
    ``$VOXHARNESS_STREAM_TOKEN``; when set, /media and /results require it."""
    if tts is None or stt is None:
        from ..drivers.sarvam import SarvamSTT, SarvamTTS

        tts = tts or SarvamTTS()
        stt = stt or SarvamSTT()
    if judge is None:
        from ..drivers.groq import GroqNaturalnessJudge

        judge = GroqNaturalnessJudge()

    config = config or CallSessionConfig()
    token = stream_token if stream_token is not None else os.environ.get("VOXHARNESS_STREAM_TOKEN")

    def authorized(request: web.Request) -> bool:
        return not token or request.query.get("token") == token

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "voxharness-media"})

    async def results(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.json_response({"status": "forbidden"}, status=403)
        call_sid = request.match_info["call_sid"]
        entry = RESULTS.get(call_sid)
        if entry is None:
            return web.json_response({"status": "unknown", "call_sid": call_sid}, status=404)
        if entry.get("status") == "running":
            return web.json_response(entry, status=202)
        return web.json_response(entry)

    async def media(request: web.Request) -> web.StreamResponse:
        if not authorized(request):
            return web.Response(status=403, text="forbidden")
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_WS_MSG_BYTES)
        await ws.prepare(request)
        ctx: _CallContext | None = None
        driver: asyncio.Task | None = None
        call_sid = "unknown"

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSING):
                        break
                    continue
                try:
                    data = json.loads(msg.data)
                except (ValueError, TypeError):
                    continue  # ignore a malformed frame; don't kill the call
                event = data.get("event")

                if event == "start":
                    start = data.get("start") or {}
                    call_sid = start.get("callSid", "unknown")
                    stream_sid = start.get("streamSid")
                    try:
                        scenario = _scenario_from_start(start, request)
                        if not stream_sid:
                            raise ValueError("start event missing streamSid")
                    except Exception as exc:  # noqa: BLE001
                        _store(call_sid, {"status": "error", "error": str(exc)})
                        log.error("call %s rejected: %s", call_sid, exc)
                        await ws.close()
                        return ws
                    session = CallSession(scenario, tts, stt, config)
                    ctx = _CallContext(ws, stream_sid, call_sid, session, judge)
                    _store(call_sid, {"status": "running"})
                    driver = asyncio.create_task(ctx.drive())

                elif event == "media" and ctx is not None:
                    media_obj = data.get("media") or {}
                    if media_obj.get("track", "inbound") == "inbound":
                        payload = media_obj.get("payload")
                        if payload:
                            try:
                                raw = base64.b64decode(payload)
                            except (ValueError, TypeError):
                                continue
                            ctx.on_inbound(raw)

                elif event == "stop":
                    break
        except Exception as exc:  # noqa: BLE001
            log.exception("media handler error for call %s", call_sid)
            if ctx is not None and RESULTS.get(call_sid, {}).get("status") == "running":
                _store(call_sid, {"status": "error", "error": f"call handler error: {exc}"})
        finally:
            if ctx is not None:
                ctx.stop()
            if driver is not None:
                try:
                    await driver
                except Exception:  # noqa: BLE001 - already recorded in RESULTS
                    pass
        return ws

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/results/{call_sid}", results)
    app.router.add_get("/media", media)  # Twilio Media Streams upgrades via HTTP GET
    return app


def serve(host: str = "0.0.0.0", port: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = port or int(os.environ.get("PORT", "8080"))
    if not os.environ.get("VOXHARNESS_STREAM_TOKEN"):
        log.warning(
            "VOXHARNESS_STREAM_TOKEN is not set: /media and /results are UNAUTHENTICATED. "
            "Anyone with this URL can spend your Sarvam/Groq credits and read transcripts. "
            "Set it on any public deployment."
        )
    log.info("voxharness media server listening on %s:%s", host, port)
    web.run_app(build_app(), host=host, port=port, print=None)


if __name__ == "__main__":  # pragma: no cover
    serve()
