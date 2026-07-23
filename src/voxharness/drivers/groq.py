"""Groq naturalness judge (real mode).

Asks a fast Groq-hosted LLM to rate how human vs robotic one agent reply
sounds, 0..100. Groq's free tier makes this cheap enough to run on every turn
of every CI call. The score is advisory by design — see the naturalness metric
docstring for why it does not gate CI unless explicitly asked to.
"""

from __future__ import annotations

import os
import re

from .base import NaturalnessJudge

_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

_PROMPT = (
    "You are grading a single reply from a voice phone agent on how natural and "
    "human it sounds to a caller, versus robotic or IVR-like. Consider warmth, "
    "phrasing, and whether it sounds scripted. Reply with ONLY an integer 0-100, "
    "where 100 is indistinguishable from a helpful human and 0 is a robotic menu. "
    "The reply is in {language}.\n\nAgent reply: \"{transcript}\""
)


class GroqNaturalnessJudge(NaturalnessJudge):
    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

    def score(self, transcript: str, language: str) -> float:
        import requests  # optional dep, imported lazily

        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise RuntimeError("GROQ_API_KEY is not set")

        resp = requests.post(
            _CHAT_URL,
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": self.model,
                "temperature": 0,
                "max_tokens": 8,
                "messages": [
                    {
                        "role": "user",
                        "content": _PROMPT.format(language=language, transcript=transcript),
                    }
                ],
            },
            timeout=30,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return self._parse_score(content)

    @staticmethod
    def _parse_score(content: str) -> float:
        match = re.search(r"\d{1,3}", content)
        if not match:
            raise RuntimeError(f"could not parse a score from Groq reply: {content!r}")
        return float(max(0, min(100, int(match.group()))))
