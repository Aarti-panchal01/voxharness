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
    """Synthesize user lines to speech to play to the agent."""

    def __init__(self, speaker: str = "meera") -> None:
        self.speaker = speaker

    def synthesize(self, text: str, language: str) -> bytes:
        import requests  # optional dep, imported lazily

        resp = requests.post(
            _TTS_URL,
            headers={"api-subscription-key": _api_key()},
            json={
                "inputs": [text],
                "target_language_code": _language_code(language),
                "speaker": self.speaker,
                "speech_sample_rate": 8000,  # telephony-grade
            },
            timeout=30,
        )
        resp.raise_for_status()
        audios = resp.json().get("audios") or []
        if not audios:
            raise RuntimeError("Sarvam TTS returned no audio")
        return base64.b64decode(audios[0])


class SarvamSTT:
    """Transcribe the agent's audio reply back to text."""

    def __init__(self, model: str = "saarika:v2") -> None:
        self.model = model

    def transcribe(self, audio_wav: bytes, language: str) -> str:
        import requests  # optional dep, imported lazily

        resp = requests.post(
            _STT_URL,
            headers={"api-subscription-key": _api_key()},
            files={"file": ("turn.wav", audio_wav, "audio/wav")},
            data={"language_code": _language_code(language), "model": self.model},
            timeout=30,
        )
        resp.raise_for_status()
        return (resp.json().get("transcript") or "").strip()
