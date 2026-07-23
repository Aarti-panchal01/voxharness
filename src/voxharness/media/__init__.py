"""Real-time media plane for voxharness --real mode.

Twilio Media Streams sends 8 kHz mono G.711 mu-law audio over a WebSocket
during a live call. This package turns that stream into the three numbers
voxharness reports:

- ``mulaw``       — pure-Python G.711 codec (no ``audioop``; it was removed in 3.13)
- ``vad``         — energy voice-activity detection to find when the agent speaks
- ``audio``       — WAV <-> 8 kHz mu-law frame conversion for Sarvam STT/TTS
- ``call_session``— the per-call turn state machine (measures real latency)
- ``server``      — the aiohttp WebSocket server Twilio connects to
"""
