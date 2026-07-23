"""Pluggable drivers.

Everything voxharness needs from the outside world sits behind two small
interfaces in ``base``: an :class:`AgentConnection` (place a call, say a line,
hear the reply) and a :class:`NaturalnessJudge` (score how human a reply
sounds). Mock implementations make the whole harness run with zero API keys;
the real implementations wire Twilio, Sarvam, and Groq.
"""
