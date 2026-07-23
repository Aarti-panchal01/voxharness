"""Originate a real call and collect the scorecard.

The CLI's --real path does not drive turns itself; it hands the whole scenario
to the deployed media server. This module places the outbound Twilio call with
a ``<Connect><Stream>`` pointing at the server (carrying the scenario as a
custom parameter), then polls the server's ``/results`` endpoint until the call
is scored.
"""

from __future__ import annotations

import base64
import json
import os
import time
from urllib.parse import urlparse

from ..scenario import Scenario


def scenario_to_b64(scenario: Scenario) -> str:
    data = {
        "version": scenario.version,
        "name": scenario.name,
        "language": scenario.language,
        "naturalness_min": scenario.naturalness_min,
        "repetition_threshold": scenario.repetition_threshold,
        "wait_for_greeting": scenario.wait_for_greeting,
        "turns": [
            {
                "speak": t.speak,
                "expect_response_within_ms": t.expect_response_within_ms,
                "expect_no_repetition": t.expect_no_repetition,
            }
            for t in scenario.turns
        ],
    }
    return base64.b64encode(json.dumps(data).encode("utf-8")).decode("ascii")


def results_base_url(ws_url: str) -> str:
    """wss://host/media -> https://host"""
    parsed = urlparse(ws_url)
    scheme = "https" if parsed.scheme in ("wss", "https") else "http"
    return f"{scheme}://{parsed.netloc}"


def run_real_call(
    scenario: Scenario,
    number: str,
    ws_url: str,
    *,
    poll_timeout_s: int = 180,
    poll_interval_s: float = 2.0,
) -> dict:
    """Place the call and return the scorecard payload from the media server."""
    import requests
    from twilio.rest import Client

    sid = os.environ["TWILIO_ACCOUNT_SID"]
    token = os.environ["TWILIO_AUTH_TOKEN"]
    from_number = os.environ["TWILIO_FROM_NUMBER"]

    # Shared secret protecting the media server (if configured). It rides in the
    # Stream URL so Twilio presents it on the WS upgrade, and on results polling.
    stream_token = os.environ.get("VOXHARNESS_STREAM_TOKEN")
    stream_url = ws_url
    if stream_token:
        stream_url += ("&" if "?" in stream_url else "?") + "token=" + stream_token

    b64 = scenario_to_b64(scenario)
    twiml = (
        "<Response><Connect>"
        f'<Stream url="{stream_url}"><Parameter name="scenario_b64" value="{b64}"/></Stream>'
        "</Connect></Response>"
    )

    client = Client(sid, token)
    call = client.calls.create(to=number, from_=from_number, twiml=twiml)
    call_sid = call.sid

    base = results_base_url(ws_url)
    params = {"token": stream_token} if stream_token else None
    deadline = time.monotonic() + poll_timeout_s
    while time.monotonic() < deadline:
        try:
            resp = requests.get(f"{base}/results/{call_sid}", params=params, timeout=15)
        except requests.RequestException:
            # transient network blip (e.g. cold-starting host) — keep polling
            time.sleep(poll_interval_s)
            continue
        if resp.status_code == 200:
            entry = resp.json()
            if entry.get("status") == "done":
                return entry["scorecard"]
            if entry.get("status") == "error":
                raise RuntimeError(f"media server error: {entry.get('error')}")
        time.sleep(poll_interval_s)

    raise TimeoutError(
        f"no scorecard for call {call_sid} within {poll_timeout_s}s "
        f"(is the media server reachable at {base}?)"
    )
