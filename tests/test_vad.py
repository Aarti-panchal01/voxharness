import struct

from voxharness.media import mulaw
from voxharness.media.vad import frame_rms, is_voiced


def _silent_frame():
    return bytes([mulaw.SILENCE_BYTE]) * 160


def _voiced_frame(amplitude=12000):
    return mulaw.encode(struct.pack("<160h", *([amplitude] * 160)))


def test_silence_not_voiced():
    assert frame_rms(_silent_frame()) < 1.0
    assert not is_voiced(_silent_frame())


def test_speech_is_voiced():
    assert frame_rms(_voiced_frame()) > 500
    assert is_voiced(_voiced_frame())


def test_empty_frame_zero_energy():
    assert frame_rms(b"") == 0.0
