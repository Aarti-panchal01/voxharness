"""Originate a real call through Dial and collect the scorecard.

Dial replacement for :mod:`twilio_call`. Instead of returning TwiML that bridges
audio into a ``<Connect><Stream>``, Dial is told once (in your account's
Self-Hosted config) to open the audio WebSocket at your server. Placing a call
is a single REST POST; Dial then connects to ``wss://<host>/dial/media/<call_id>``
and the media server drives the scenario exactly as it does for Twilio.

Env:
    DIAL_API_KEY        - Bearer token for the Dial REST API
    DIAL_FROM_NUMBER    - your provisioned Dial number (E.164)
    VOXHARNESS_STREAM_TOKEN (optional) - passed through to /results polling

Prereq (one-time, in Dial): enable Self-Hosted mode, audio variant, format
``mulaw_8000``, pointing at ``wss://<your-host>/dial/media`` (Dial appends the
call id). See docs.getdial.ai self-hosted-audio-protocol.
"""

from __future__ import annotations

import os
import time

# Reuse the wire-neutral helpers; only origination differs from Twilio.
from .twilio_call import results_base_url, scenario_to_b64
from ..scenario import Scenario

DIAL_API = "https://api.getdial.ai/v1/calls"


SELF_HOSTED_API = "https://api.getdial.ai/v1/self-hosted"


def _pin_scenario_on_ws_url(session, headers: dict, b64: str) -> str:
    """Dial's /v1/calls has no per-call metadata and no per-call wsUrl, so the
    scenario is delivered by pinning ``?scenario_b64=`` onto the account's
    self-hosted audio wsUrl (the media server reads it on connect). Returns the
    original base wsUrl so the caller can restore it afterwards."""
    cfg = session.get(SELF_HOSTED_API, headers=headers, timeout=30)
    cfg.raise_for_status()
    audio = cfg.json().get("audio") or {}
    base_ws = (audio.get("wsUrl") or "").split("?", 1)[0]
    if not base_ws:
        raise RuntimeError(
            "Dial self-hosted audio mode is not configured (no wsUrl). Enable it "
            "in your Dial account: Self-Hosted -> audio -> wss://<host>/dial/media"
        )
    _save_ws_url(session, headers, f"{base_ws}?scenario_b64={b64}")
    return base_ws


def _save_ws_url(session, headers: dict, ws_url: str) -> None:
    r = session.post(
        SELF_HOSTED_API,
        headers=headers,
        json={
            "action": "save",
            "config": {
                "type": "audio",
                "wsUrl": ws_url,
                "audioInboundFormat": "mulaw_8000",
                "audioOutboundFormat": "mulaw_8000",
            },
        },
        timeout=30,
    )
    r.raise_for_status()


def run_real_call(
    scenario: Scenario,
    number: str,
    ws_url: str,
    *,
    poll_timeout_s: int = 180,
    poll_interval_s: float = 2.0,
) -> dict:
    """Place the Dial call and return the scorecard from the media server."""
    import requests

    api_key = os.environ["DIAL_API_KEY"]
    from_number = os.environ["DIAL_FROM_NUMBER"]
    b64 = scenario_to_b64(scenario)
    headers = {"Authorization": f"Bearer {api_key}"}
    session = requests.Session()

    base_ws = _pin_scenario_on_ws_url(session, headers, b64)
    try:
        resp = session.post(
            DIAL_API,
            headers=headers,
            json={
                "to": number,
                "fromNumber": from_number,
                # Required by the API. In self-hosted audio mode voxharness is the
                # voice pipeline, so this is a formality, not the live prompt.
                "outboundInstruction": "voxharness self-hosted audio test harness; the harness drives the conversation.",
            },
            timeout=30,
        )
        resp.raise_for_status()
        call_sid = resp.json()["call"]["id"]  # same id Dial puts in the wss path

        base = results_base_url(ws_url)
        stream_token = os.environ.get("VOXHARNESS_STREAM_TOKEN")
        params = {"token": stream_token} if stream_token else None
        deadline = time.monotonic() + poll_timeout_s
        while time.monotonic() < deadline:
            try:
                r = session.get(f"{base}/results/{call_sid}", params=params, timeout=15)
            except requests.RequestException:
                time.sleep(poll_interval_s)
                continue
            if r.status_code == 200:
                entry = r.json()
                if entry.get("status") == "done":
                    return entry["scorecard"]
                if entry.get("status") == "error":
                    raise RuntimeError(f"media server error: {entry.get('error')}")
            time.sleep(poll_interval_s)

        raise TimeoutError(
            f"no scorecard for call {call_sid} within {poll_timeout_s}s "
            f"(is the media server reachable at {base}?)"
        )
    finally:
        # Leave the account's wsUrl as we found it (without the pinned query).
        try:
            _save_ws_url(session, headers, base_ws)
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass
