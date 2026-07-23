"""Twilio telephony driver (real mode).

This is the driver that places an actual outbound call to the agent under
test and measures time-to-first-audio over the real PSTN path — the number
that no datacenter benchmark captures.

Honest status for v0.1
-----------------------
Placing the call is implemented here (Twilio REST). The turn-by-turn audio
loop runs over Twilio Media Streams, which requires a public ``wss://``
endpoint (``VOXHARNESS_PUBLIC_WS_URL``) that Twilio connects back to, plus a
small media server that:

  1. streams the Sarvam-synthesized user line down to the call,
  2. buffers inbound agent audio,
  3. detects the agent's turn start to stamp latency, and
  4. hands the buffered audio to Sarvam STT for the transcript.

That media server is the next milestone. Until it lands, ``open()`` will
place the call and ``send_user_utterance`` raises a clear, actionable error
instead of returning a fake measurement. The mock driver is the fully verified
path for v0.1 — voxharness never invents a latency number it did not measure.
"""

from __future__ import annotations

import os

from .base import AgentConnection, AgentResponse
from .sarvam import SarvamSTT, SarvamTTS


class TwilioAgentConnection(AgentConnection):
    def __init__(self, agent_number: str) -> None:
        self.agent_number = agent_number
        self.from_number = os.environ.get("TWILIO_FROM_NUMBER")
        self.public_ws_url = os.environ.get("VOXHARNESS_PUBLIC_WS_URL")
        self._client = None
        self._call_sid: str | None = None
        self._tts = SarvamTTS()
        self._stt = SarvamSTT()

    def open(self) -> None:
        from twilio.rest import Client  # optional dep, imported lazily

        sid = os.environ.get("TWILIO_ACCOUNT_SID")
        token = os.environ.get("TWILIO_AUTH_TOKEN")
        if not (sid and token and self.from_number):
            raise RuntimeError(
                "real mode needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and "
                "TWILIO_FROM_NUMBER in the environment"
            )
        if not self.public_ws_url:
            raise RuntimeError(
                "real mode needs VOXHARNESS_PUBLIC_WS_URL (a public wss:// endpoint "
                "for Twilio Media Streams). See the Twilio driver docstring."
            )

        self._client = Client(sid, token)
        twiml = (
            f'<Response><Connect><Stream url="{self.public_ws_url}"/></Connect></Response>'
        )
        call = self._client.calls.create(
            to=self.agent_number,
            from_=self.from_number,
            twiml=twiml,
        )
        self._call_sid = call.sid

    def send_user_utterance(self, text: str, language: str) -> AgentResponse:
        # The media-stream loop is the next milestone; do not fabricate a result.
        raise NotImplementedError(
            "real-mode turn loop (Twilio Media Streams media server) is not yet "
            "implemented in v0.1. Run without --real to use the verified mock path. "
            "Tracking: the media server described in this module's docstring."
        )

    def close(self) -> None:
        if self._client and self._call_sid:
            try:
                self._client.calls(self._call_sid).update(status="completed")
            except Exception:
                # Best-effort hangup; never mask the original error on the way out.
                pass
        self._call_sid = None


# Placeholder so callers can reference the returned type; real AgentResponse is
# constructed by the media server once implemented.
__all__ = ["TwilioAgentConnection", "AgentResponse"]
