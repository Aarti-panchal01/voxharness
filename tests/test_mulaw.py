import struct

from voxharness.media import mulaw


def test_codeword_invariant_except_negative_zero():
    # encode(decode(u)) == u for every byte, except 0x7F which is the mu-law
    # negative-zero alias (both 0x7F and 0xFF decode to 0; encode canonicalizes
    # to 0xFF). This is a defined property of G.711, not a codec bug.
    failures = [u for u in range(256) if mulaw.encode_sample(mulaw.decode_sample(u)) != u]
    assert failures == [0x7F]


def test_silence():
    assert mulaw.encode_sample(0) == 0xFF
    assert mulaw.decode_sample(0xFF) == 0


def test_roundtrip_is_close():
    pcm = struct.pack("<4h", 0, 20000, -20000, 100)
    out = struct.unpack("<4h", mulaw.decode(mulaw.encode(pcm)))
    assert out[0] == 0
    assert abs(out[1] - 20000) < 400
    assert abs(out[2] + 20000) < 400


def test_encode_length_halves():
    pcm = b"\x00" * 320  # 160 samples
    assert len(mulaw.encode(pcm)) == 160


def test_empty():
    assert mulaw.encode(b"") == b""
    assert mulaw.decode(b"") == b""
