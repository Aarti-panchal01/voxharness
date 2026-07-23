"""G.711 mu-law codec, pure Python.

Twilio Media Streams carries 8 kHz mono mu-law. The stdlib ``audioop`` that
used to do this was removed in Python 3.13 (PEP 594), so voxharness ships its
own codec: no dependency, identical on every Python and OS, and small enough
to read. This is the standard Sun/G.711 reference algorithm.
"""

from __future__ import annotations

import struct

_BIAS = 0x84  # 132
_CLIP = 32635

# Upper bound of each mu-law segment, used to pick the exponent on encode.
_SEG_END = (0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF, 0x3FFF, 0x7FFF)

# The mu-law byte for digital silence.
SILENCE_BYTE = 0xFF


def encode_sample(sample: int) -> int:
    """Signed 16-bit PCM sample -> one mu-law byte."""
    sign = 0x80 if sample < 0 else 0x00
    if sign:
        sample = -sample
    if sample > _CLIP:
        sample = _CLIP
    sample += _BIAS

    exponent = 7
    for i, seg_end in enumerate(_SEG_END):
        if sample <= seg_end:
            exponent = i
            break
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


def decode_sample(u: int) -> int:
    """One mu-law byte -> signed 16-bit PCM sample."""
    u = ~u & 0xFF
    sign = u & 0x80
    exponent = (u >> 4) & 0x07
    mantissa = u & 0x0F
    magnitude = (((mantissa << 3) + _BIAS) << exponent) - _BIAS
    return -magnitude if sign else magnitude


def encode(pcm16_le: bytes) -> bytes:
    """Little-endian 16-bit PCM bytes -> mu-law bytes."""
    n = len(pcm16_le) // 2
    if n == 0:
        return b""
    samples = struct.unpack("<%dh" % n, pcm16_le[: n * 2])
    return bytes(encode_sample(s) for s in samples)


def decode(ulaw: bytes) -> bytes:
    """mu-law bytes -> little-endian 16-bit PCM bytes."""
    if not ulaw:
        return b""
    return struct.pack("<%dh" % len(ulaw), *(decode_sample(b) for b in ulaw))
