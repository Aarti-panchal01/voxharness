import io
import struct
import wave

from voxharness.media.audio import (
    FRAME_BYTES,
    pcm8k_to_ulaw_frames,
    ulaw_to_wav8k,
    wav_to_pcm8k_mono,
    wav_to_ulaw_frames,
)


def _wav(samples, rate=8000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))
    return buf.getvalue()


def test_frames_are_fixed_size_and_padded():
    wav = _wav([0] * 250)  # not a multiple of 160
    frames = wav_to_ulaw_frames(wav)
    assert all(len(f) == FRAME_BYTES for f in frames)
    assert len(frames) == 2  # 250 -> 160 + padded 90


def test_resample_16k_to_8k_halves_length():
    pcm = wav_to_pcm8k_mono(_wav([0] * 1600, rate=16000))
    # ~800 samples * 2 bytes
    assert 1500 <= len(pcm) <= 1700


def test_downmix_stereo_to_mono():
    stereo = []
    for i in range(100):
        stereo += [1000, 1000]
    pcm = wav_to_pcm8k_mono(_wav(stereo, channels=2))
    assert len(pcm) == 200  # 100 mono samples * 2 bytes


def test_ulaw_to_wav_roundtrips_through_wave():
    frames = pcm8k_to_ulaw_frames(b"\x00" * 320)
    wav = ulaw_to_wav8k(b"".join(frames))
    with wave.open(io.BytesIO(wav), "rb") as w:
        assert w.getframerate() == 8000
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
