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
import hashlib
import hmac
import json
import logging
import os

from aiohttp import WSMsgType, web

from ..metrics.repetition import detect_repetition
from ..scenario import Scenario, parse_scenario
from ..scorecard import render_json
from .call_session import CallSession, CallSessionConfig

log = logging.getLogger("voxharness.media")

# Finished/in-flight scorecards until the CLI polls them. Bounded (see _store).
RESULTS: dict[str, dict] = {}
MAX_RESULTS = 500
MAX_WS_MSG_BYTES = 65536  # a Twilio media frame is ~1KB; anything huge is abuse

# Live event fan-out: per-call set of subscriber queues (the SSE endpoint).
# Lets the web frontend watch a call turn-by-turn in real time.
SUBSCRIBERS: dict[str, set["asyncio.Queue[dict]"]] = {}


def _store(call_sid: str, entry: dict) -> None:
    """Record a result, evicting the oldest so the store can't grow unbounded."""
    RESULTS[call_sid] = entry
    while len(RESULTS) > MAX_RESULTS:
        RESULTS.pop(next(iter(RESULTS)))


def publish(call_sid: str, event: dict) -> None:
    """Broadcast a live event to every SSE subscriber of this call."""
    for q in list(SUBSCRIBERS.get(call_sid, ())):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass  # a slow client falling behind must not stall the call


def _count_reps(session: CallSession) -> int:
    transcripts = [m.agent_transcript for m in session._measurements]
    return len(detect_repetition(transcripts, session.scenario.repetition_threshold).hits)


# Scenario used for INBOUND calls (your agent dials voxharness) when none is
# configured. Override with VOXHARNESS_INBOUND_SCENARIO_B64 (base64 of a
# scenario JSON). No human is ever involved — voxharness plays the customer.
DEFAULT_INBOUND_SCENARIO = {
    "version": 1,
    "name": "inbound-default",
    "language": "hindi",
    "naturalness_min": 70,
    "wait_for_greeting": True,
    "turns": [
        {"speak": "Namaste, main ek chhoti si baat karna chahti hoon.", "expect_response_within_ms": 1400, "expect_no_repetition": True},
        {"speak": "Kya aap mujhe apni service ke baare mein bata sakte hain?", "expect_response_within_ms": 1400, "expect_no_repetition": True},
    ],
}


def _inbound_scenario_b64() -> str:
    raw = os.environ.get("VOXHARNESS_INBOUND_SCENARIO_B64")
    if raw:
        return raw
    return base64.b64encode(json.dumps(DEFAULT_INBOUND_SCENARIO).encode()).decode()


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


# --- Dial Self-Hosted Audio Protocol framing (mulaw_8000, same bytes as Twilio) ---
# Dial keys the socket by the call_id in the URL path, so outbound frames carry
# no stream id: {"type": "media", "payload": "<base64>"}.
def _dial_media(ulaw_frame: bytes) -> str:
    return json.dumps({"type": "media", "payload": base64.b64encode(ulaw_frame).decode("ascii")})


def _dial_mark(name: str) -> str:
    return json.dumps({"type": "mark", "name": name})


def _dial_authorized(request: web.Request) -> bool:
    """Verify Dial's HMAC-SHA256 handshake signature (X-Dial-Signature).

    Opt-in like the Twilio stream token: if DIAL_SIGNING_SECRET is unset we skip
    verification. NOTE: confirm the exact signing base (path+query vs. full URL)
    against Dial's live docs before trusting this in production.
    """
    secret = os.environ.get("DIAL_SIGNING_SECRET")
    if not secret:
        return True
    sig = request.headers.get("X-Dial-Signature", "")
    expect = hmac.new(secret.encode(), request.path_qs.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expect)


class _CallContext:
    """Coordinates the receive loop and the turn driver for one call."""

    def __init__(self, ws, stream_sid, call_sid, session, judge, *,
                 encode_media=None, encode_mark=None):
        self.ws = ws
        self.stream_sid = stream_sid
        self.call_sid = call_sid
        self.session = session
        self.judge = judge
        self.agent_done = asyncio.Event()
        self.stopped = False
        # Wire encoders default to the Twilio framing; the Dial handler injects
        # its own so the driver below stays protocol-agnostic.
        self.encode_media = encode_media or (lambda frame: _outbound_media(stream_sid, frame))
        self.encode_mark = encode_mark or (lambda name: _mark(stream_sid, name))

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
            await self.ws.send_str(self.encode_media(frame))
            next_t += step
            delay = next_t - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        await self.ws.send_str(self.encode_mark(f"turn-{self.session._turn_index}"))

    async def drive(self) -> None:
        """Optionally hear the agent's greeting, then play each user turn and
        wait for the agent to respond. Publishes live events for SSE subscribers."""
        sid = self.call_sid
        total = len(self.session.scenario.turns)
        try:
            publish(sid, {"type": "phase", "phase": "live"})
            if self.session.wait_for_greeting and not self.stopped:
                self.session.begin_greeting_listen(self._now())
                await self._await_agent()

            while not self.stopped:
                # TTS is a blocking network call; keep it off the event loop.
                frames = await asyncio.to_thread(self.session.next_user_frames)
                if frames is None:
                    break
                idx = self.session._turn_index
                publish(sid, {"type": "user", "index": idx, "text": self.session.scenario.turns[idx].speak})
                await self._play(frames)
                self.session.on_user_playback_complete(self._now())
                await self._await_agent()

                ms = self.session._measurements
                if ms and ms[-1].index == idx:
                    m = ms[-1]
                    publish(sid, {
                        "type": "agent",
                        "index": idx,
                        "text": m.agent_transcript,
                        "latencyMs": round(m.latency_ms),
                        "latencyPass": bool(m.responded and m.latency_ms <= m.budget_ms),
                        "responded": m.responded,
                    })
                    publish(sid, {
                        "type": "metrics",
                        "avgLatencyMs": round(sum(x.latency_ms for x in ms) / len(ms)),
                        "repetitions": _count_reps(self.session),
                        "progress": (idx + 1) / max(1, total),
                    })

            result = await asyncio.to_thread(self.session.build_result, self.judge)
            if not result.turns:
                _store(sid, {"status": "error", "error": "call ended before any turn completed"})
                publish(sid, {"type": "done", "passed": False, "error": "no turns completed", "scorecard": None})
            else:
                payload = json.loads(render_json(result))
                _store(sid, {"status": "done", "scorecard": payload})
                publish(sid, {
                    "type": "done",
                    "passed": payload["overall_passed"],
                    "avgLatencyMs": payload["avg_latency_ms"],
                    "naturalness": payload["avg_naturalness"],
                    "repetitions": _count_reps(self.session),
                    "scorecard": payload,
                })
                log.info("call %s scored", sid)
        except Exception as exc:  # noqa: BLE001 - report, never crash the server
            log.exception("driver failed for call %s", sid)
            _store(sid, {"status": "error", "error": str(exc)})
            publish(sid, {"type": "done", "passed": False, "error": str(exc), "scorecard": None})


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

    # The web dashboard is cross-origin (Vercel), so results + events are CORS-open.
    CORS = {"Access-Control-Allow-Origin": "*"}

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "voxharness-media"})

    async def results(request: web.Request) -> web.Response:
        if not authorized(request):
            return web.json_response({"status": "forbidden"}, status=403, headers=CORS)
        call_sid = request.match_info["call_sid"]
        entry = RESULTS.get(call_sid)
        if entry is None:
            return web.json_response({"status": "unknown", "call_sid": call_sid}, status=404, headers=CORS)
        if entry.get("status") == "running":
            return web.json_response(entry, status=202, headers=CORS)
        return web.json_response(entry, headers=CORS)

    async def events(request: web.Request) -> web.StreamResponse:
        """Server-Sent Events: live turn-by-turn stream for one call.

        Terminal calls replay their final state and close; a running call is
        streamed until 'done'; an unknown call emits {type:'unknown'} so the
        client can fall back. Each message is `data: <json>\\n\\n`."""
        if not authorized(request):
            return web.json_response({"status": "forbidden"}, status=403, headers=CORS)
        call_sid = request.match_info["call_sid"]
        resp = web.StreamResponse(
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
                **CORS,
            }
        )
        await resp.prepare(request)

        async def send(ev: dict) -> None:
            await resp.write(f"data: {json.dumps(ev)}\n\n".encode())

        entry = RESULTS.get(call_sid)
        if entry is None:
            await send({"type": "unknown"})
            return resp
        if entry.get("status") == "done":
            sc = entry["scorecard"]
            await send({
                "type": "done",
                "passed": sc["overall_passed"],
                "avgLatencyMs": sc["avg_latency_ms"],
                "naturalness": sc["avg_naturalness"],
                "scorecard": sc,
            })
            return resp
        if entry.get("status") == "error":
            await send({"type": "done", "passed": False, "error": entry.get("error"), "scorecard": None})
            return resp

        q: "asyncio.Queue[dict]" = asyncio.Queue(maxsize=200)
        SUBSCRIBERS.setdefault(call_sid, set()).add(q)
        try:
            await send({"type": "phase", "phase": "live"})
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    await resp.write(b": ping\n\n")  # heartbeat keeps proxies open
                    continue
                await send(ev)
                if ev.get("type") == "done":
                    break
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            subs = SUBSCRIBERS.get(call_sid)
            if subs:
                subs.discard(q)
                if not subs:
                    SUBSCRIBERS.pop(call_sid, None)
        return resp

    async def inbound_twiml(request: web.Request) -> web.Response:
        """Twilio Voice webhook for INBOUND mode: point your voxharness Twilio
        number's 'A call comes in' webhook here. When your agent dials the
        number, Twilio hits this and we return TwiML that bridges the call's
        audio to /media with the scenario. voxharness then plays the customer
        and scores the agent — no human answers."""
        host = (
            os.environ.get("VOXHARNESS_PUBLIC_HOST")
            or request.headers.get("X-Forwarded-Host")
            or request.headers.get("Host")
            or request.host
        )
        b64 = request.query.get("scenario_b64") or _inbound_scenario_b64()
        token_param = f'<Parameter name="token" value="{token}"/>' if token else ""
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Response><Connect><Stream url="wss://{host}/media">'
            f'<Parameter name="scenario_b64" value="{b64}"/>{token_param}'
            "</Stream></Connect></Response>"
        )
        return web.Response(text=twiml, content_type="text/xml")

    async def media(request: web.Request) -> web.StreamResponse:
        # Accept the WS upgrade with a CLEAN url. Twilio Media Streams can fail
        # its handshake (error 31920) when the wss URL carries a query string,
        # so the token is NOT read from the query here — it is validated from the
        # Stream's <Parameter name="token"> in the 'start' event below.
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
                    params = start.get("customParameters") or {}
                    provided = params.get("token") or request.query.get("token")
                    if token and provided != token:
                        _store(call_sid, {"status": "error", "error": "unauthorized: missing or invalid stream token"})
                        log.error("call %s rejected: bad stream token", call_sid)
                        await ws.close()
                        return ws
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

    async def dial_media(request: web.Request) -> web.StreamResponse:
        """Dial Self-Hosted Audio Protocol WebSocket (replaces /media for Dial).

        Dial opens one socket per call at wss://<host>/dial/media/<call_id> and
        speaks JSON frames with a top-level ``type``. Configure the self-hosted
        audio format as ``mulaw_8000`` so the payload bytes match what CallSession
        already produces/consumes — no transcoding. The scenario rides on the
        connection: ``?scenario_b64=`` on the configured URL, or ``call_connected``
        metadata; falls back to the default inbound scenario."""
        if not _dial_authorized(request):
            return web.json_response({"status": "forbidden"}, status=403)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_WS_MSG_BYTES)
        await ws.prepare(request)
        call_sid = request.match_info["call_id"]
        ctx: _CallContext | None = None
        driver: asyncio.Task | None = None

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSING):
                        break
                    continue
                try:
                    data = json.loads(msg.data)
                except (ValueError, TypeError):
                    continue
                mtype = data.get("type")

                if mtype == "call_connected":
                    meta = data.get("metadata") or {}
                    b64 = request.query.get("scenario_b64") or meta.get("scenario_b64") or _inbound_scenario_b64()
                    try:
                        scenario = parse_scenario(json.loads(base64.b64decode(b64)))
                    except Exception as exc:  # noqa: BLE001
                        _store(call_sid, {"status": "error", "error": f"bad scenario: {exc}"})
                        log.error("dial call %s rejected: %s", call_sid, exc)
                        await ws.close()
                        return ws
                    session = CallSession(scenario, tts, stt, config)
                    ctx = _CallContext(ws, None, call_sid, session, judge,
                                       encode_media=_dial_media, encode_mark=_dial_mark)
                    _store(call_sid, {"status": "running"})
                    driver = asyncio.create_task(ctx.drive())

                elif mtype == "media" and ctx is not None:
                    payload = data.get("payload")  # top-level base64, not nested under media.payload
                    if payload:
                        try:
                            ctx.on_inbound(base64.b64decode(payload))
                        except (ValueError, TypeError):
                            continue

                elif mtype == "ping_pong":
                    await ws.send_str(json.dumps({"type": "ping_pong"}))

                elif mtype == "call_ended":
                    break
        except Exception as exc:  # noqa: BLE001
            log.exception("dial media handler error for call %s", call_sid)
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
    app.router.add_get("/events/{call_sid}", events)  # SSE live stream for the web UI
    app.router.add_get("/media", media)  # Twilio Media Streams upgrades via HTTP GET
    app.router.add_get("/dial/media/{call_id}", dial_media)  # Dial Self-Hosted Audio Protocol
    app.router.add_post("/twiml/inbound", inbound_twiml)  # inbound: agent dials in
    app.router.add_get("/twiml/inbound", inbound_twiml)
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
