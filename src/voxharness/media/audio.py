"""Audio glue between Sarvam and Twilio.

Sarvam TTS gives us WAV; Twilio wants 8 kHz mu-law frames. Sarvam STT wants
WAV; Twilio gave us 8 kHz mu-law. This module converts both directions and
nothing else, so the codec and the transport stay decoupled.
"""

from __future__ import annotations

import io
import struct
import wave

from . import mulaw

TELEPHONY_RATE = 8000
FRAME_BYTES = 160  # 20 ms of 8 kHz mu-law (160 samples, 1 byte each)


def _downmix_to_mono(pcm16_le: bytes, channels: int) -> bytes:
    if channels <= 1:
        return pcm16_le
    n = len(pcm16_le) // 2
    samples = struct.unpack("<%dh" % n, pcm16_le[: n * 2])
    mono = []
    for i in range(0, len(samples) - channels + 1, channels):
        frame = samples[i : i + channels]
        mono.append(int(sum(frame) / channels))
    return struct.pack("<%dh" % len(mono), *mono)


def _resample_linear(pcm16_le: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate:
        return pcm16_le
    n = len(pcm16_le) // 2
    if n == 0:
        return b""
    src = struct.unpack("<%dh" % n, pcm16_le[: n * 2])
    out_len = max(1, int(n * dst_rate / src_rate))
    out = []
    for i in range(out_len):
        pos = i * (n - 1) / max(1, out_len - 1) if out_len > 1 else 0
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        frac = pos - lo
        out.append(int(src[lo] * (1 - frac) + src[hi] * frac))
    return struct.pack("<%dh" % len(out), *out)


def wav_to_pcm8k_mono(wav_bytes: bytes) -> bytes:
    """Decode any PCM WAV to 8 kHz mono little-endian 16-bit PCM."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        channels = w.getnchannels()
        sampwidth = w.getsampwidth()
        rate = w.getframerate()
        frames = w.readframes(w.getnframes())

    if sampwidth == 1:
        # 8-bit WAV is unsigned; shift to signed 16-bit.
        frames = struct.pack(
            "<%dh" % len(frames), *((b - 128) << 8 for b in frames)
        )
    elif sampwidth != 2:
        raise ValueError(f"unsupported WAV sample width: {sampwidth} bytes")

    frames = _downmix_to_mono(frames, channels)
    frames = _resample_linear(frames, rate, TELEPHONY_RATE)
    return frames


def pcm8k_to_ulaw_frames(pcm16_le: bytes, frame_bytes: int = FRAME_BYTES) -> list[bytes]:
    """8 kHz PCM -> a list of fixed-size mu-law frames, silence-padded."""
    ulaw = mulaw.encode(pcm16_le)
    frames = [ulaw[i : i + frame_bytes] for i in range(0, len(ulaw), frame_bytes)]
    if frames and len(frames[-1]) < frame_bytes:
        pad = bytes([mulaw.SILENCE_BYTE]) * (frame_bytes - len(frames[-1]))
        frames[-1] = frames[-1] + pad
    return frames


def wav_to_ulaw_frames(wav_bytes: bytes) -> list[bytes]:
    """Sarvam TTS WAV -> Twilio-ready mu-law frames."""
    return pcm8k_to_ulaw_frames(wav_to_pcm8k_mono(wav_bytes))


def ulaw_to_wav8k(ulaw: bytes) -> bytes:
    """Collected agent mu-law audio -> WAV bytes for Sarvam STT."""
    pcm = mulaw.decode(ulaw)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TELEPHONY_RATE)
        w.writeframes(pcm)
    return buf.getvalue()
