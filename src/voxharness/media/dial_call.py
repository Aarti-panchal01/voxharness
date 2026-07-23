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

    # The scenario rides as call metadata; the media server also accepts it as a
    # ?scenario_b64= query on the configured self-hosted URL, if metadata isn't
    # forwarded to call_connected on your plan.
    resp = requests.post(
        DIAL_API,
        headers={"Authorization": f"Bearer {api_key}"},
        json={"to": number, "from": from_number, "metadata": {"scenario_b64": b64}},
        timeout=30,
    )
    resp.raise_for_status()
    call_sid = resp.json()["id"]  # same id Dial puts in the wss path

    base = results_base_url(ws_url)
    stream_token = os.environ.get("VOXHARNESS_STREAM_TOKEN")
    params = {"token": stream_token} if stream_token else None
    deadline = time.monotonic() + poll_timeout_s
    while time.monotonic() < deadline:
        try:
            r = requests.get(f"{base}/results/{call_sid}", params=params, timeout=15)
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
