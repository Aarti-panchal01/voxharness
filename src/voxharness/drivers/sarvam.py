"""Sarvam AI drivers — speech-to-text and text-to-speech for Indian languages.

Used only in real mode. voxharness synthesizes each scripted user line with
Sarvam TTS to play down the phone, and transcribes the agent's audio back with
Sarvam STT. Network/credential errors are surfaced clearly rather than
swallowed — a silent STT failure would corrupt every downstream metric.

API shapes follow Sarvam's public REST endpoints. Kept behind this driver so
any contract drift is a one-file change.
"""

from __future__ import annotations

import base64
import os

# Sarvam expects BCP-47-ish codes; map from the friendly scenario language.
LANGUAGE_CODES = {
    "hindi": "hi-IN",
    "kannada": "kn-IN",
    "telugu": "te-IN",
    "tamil": "ta-IN",
    "english": "en-IN",
}

_TTS_URL = "https://api.sarvam.ai/text-to-speech"
_STT_URL = "https://api.sarvam.ai/speech-to-text"


def _language_code(language: str) -> str:
    code = LANGUAGE_CODES.get(language.lower())
    if not code:
        raise ValueError(
            f"unsupported language '{language}'. "
            f"supported: {', '.join(sorted(LANGUAGE_CODES))}"
        )
    return code


def _api_key() -> str:
    key = os.environ.get("SARVAM_API_KEY")
    if not key:
        raise RuntimeError("SARVAM_API_KEY is not set")
    return key


class SarvamTTS:
    """Synthesize user lines to speech to play to the agent.

    Defaults track Sarvam's current Bulbul model (v2). The old v1 speaker
    'meera' is gone and returns HTTP 400, so the default speaker is 'anushka'
    (a valid v2 voice). Model and speaker are overridable via env.
    """

    def __init__(self, speaker: str | None = None, model: str | None = None) -> None:
        self.speaker = speaker or os.environ.get("SARVAM_TTS_SPEAKER", "anushka")
        self.model = model or os.environ.get("SARVAM_TTS_MODEL", "bulbul:v2")

    def synthesize(self, text: str, language: str) -> bytes:
        import requests  # optional dep, imported lazily

        resp = requests.post(
            _TTS_URL,
            headers={"api-subscription-key": _api_key()},
            json={
                "inputs": [text],
                "target_language_code": _language_code(language),
                "speaker": self.speaker,
                "model": self.model,
                "speech_sample_rate": 8000,  # telephony-grade
            },
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"Sarvam TTS {resp.status_code}: {resp.text[:300]}")
        audios = resp.json().get("audios") or []
        if not audios:
            raise RuntimeError("Sarvam TTS returned no audio")
        return base64.b64decode(audios[0])


class SarvamSTT:
    """Transcribe the agent's audio reply back to text."""

    def __init__(self, model: str | None = None) -> None:
        # saarika:v2 is deprecated; v2.5 is the current STT model. Overridable.
        self.model = model or os.environ.get("SARVAM_STT_MODEL", "saarika:v2.5")

    def transcribe(self, audio_wav: bytes, language: str) -> str:
        import requests  # optional dep, imported lazily

        resp = requests.post(
            _STT_URL,
            headers={"api-subscription-key": _api_key()},
            files={"file": ("turn.wav", audio_wav, "audio/wav")},
            data={"language_code": _language_code(language), "model": self.model},
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"Sarvam STT {resp.status_code}: {resp.text[:300]}")
        return (resp.json().get("transcript") or "").strip()
