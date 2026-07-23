"""Energy-based voice-activity detection.

To measure real time-to-first-token we need to know the instant the agent
starts speaking, not just when audio frames start arriving (Twilio streams
silence frames continuously). A simple RMS energy gate over each 20 ms mu-law
frame is enough to separate speech from line silence / comfort noise, and it
has no model dependency so it can never make a run flaky.
"""

from __future__ import annotations

import math

from .mulaw import decode_sample

# RMS threshold on 16-bit sample scale. Line silence sits near 0; speech is
# well above this. Tunable per deployment / noisy trunk.
DEFAULT_RMS_THRESHOLD = 500.0


def frame_rms(ulaw_frame: bytes) -> float:
    """Root-mean-square energy of a mu-law frame, on the 16-bit PCM scale."""
    if not ulaw_frame:
        return 0.0
    total = 0
    for b in ulaw_frame:
        s = decode_sample(b)
        total += s * s
    return math.sqrt(total / len(ulaw_frame))


def is_voiced(ulaw_frame: bytes, threshold: float = DEFAULT_RMS_THRESHOLD) -> bool:
    return frame_rms(ulaw_frame) >= threshold
