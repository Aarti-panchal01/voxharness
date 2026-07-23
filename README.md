# voxharness

**A CI harness that tests voice AI agents over real phone calls, automatically.**

Voice teams test their agents by calling their own number and listening. Every
code change, by hand, in every language they support. It does not scale, it is
not reproducible, and the number that actually hangs callers up, the dead air
before the agent responds, never shows up in a unit test.

`voxharness` turns that manual call into one command you can run in CI:

```bash
voxharness dial --number +91XXXXXXXXXX --scenario examples/basic-hindi-kyc.yaml
```

It dials your agent, runs a scripted conversation from a YAML file, and scores
three things that come straight from shipping multilingual voice in production:

1. **Response latency** — does the agent start answering within budget (target sub-1.4s)?
2. **Repetition** — does the agent ever ask the same question twice in one call?
3. **Naturalness** — how human vs robotic does it sound?

Then it prints a scorecard and returns a non-zero exit code if a hard check
regressed, so it fails your build the same way a broken test would.

---

## Why this exists

The 2026 voice-AI stack has good testing SaaS (Cekura, Hamming, Coval), but
they are closed platforms you upload your agent to. There is no open,
self-hostable harness that runs **inside your own CI**, over the **real
telephony path** (jitter, codecs, end-of-turn timing), with **Indian languages
as a first-class citizen**. Latency measured on a clean datacenter socket is
not the number that matters. Latency measured over the phone is.

voxharness is that harness.

---

## Install

```bash
# core (mock mode, zero credentials)
pip install -e .

# real mode (places actual phone calls)
pip install -e ".[real]"
```

Requires Python 3.10+.

## Quick start (no credentials needed)

voxharness ships with **mock drivers**, so you can see it work end to end
before wiring up any APIs:

```bash
voxharness dial --scenario examples/basic-hindi-kyc.yaml --mock
```

### The scorecard

```
====================================================================
  voxharness scorecard  ::  basic-hindi-kyc  (hindi)
====================================================================

  Turn 1  user: Namaste, mera naam Aarti hai
           agent: Namaste! Main aapki kaise madad kar sakti hoon?
    latency      PASS  909ms / 1400ms budget (+491ms)
    repetition   PASS  no earlier turn echoed
    naturalness  PASS  92/100 (min 70)

  Turn 2  user: Mujhe apna account band karna hai
           agent: Zaroor, main aapka account detail dekh rahi hoon.
    latency      PASS  895ms / 1400ms budget (+505ms)
    repetition   PASS  no earlier turn echoed
    naturalness  PASS  92/100 (min 70)

--------------------------------------------------------------------
  avg latency: 902ms   avg naturalness: 92/100
  OVERALL: PASS
====================================================================
```

Add `--json` for a machine-readable scorecard you can post on a PR.

---

## Scenario format

A scenario is a small YAML file. A teammate who does not write Python can read
and edit it.

```yaml
version: 1
name: basic-hindi-kyc
language: hindi              # hindi | kannada | telugu | tamil | english
naturalness_min: 70         # optional, 0-100
repetition_threshold: 0.85  # optional, 0-1 similarity to count as a repeat
turns:
  - speak: "Namaste, mera naam Aarti hai"
    expect_response_within_ms: 1400
    expect_no_repetition: true
  - speak: "Mujhe apna account band karna hai"
    expect_response_within_ms: 1400
```

- `speak` — the user line voxharness says to your agent.
- `expect_response_within_ms` — latency budget for that turn (defaults to 1400).
- `expect_no_repetition` — fail the turn if the agent's reply echoes an earlier one.

More examples in [`examples/`](examples/).

---

## The three metrics

| Metric | What it measures | Gates CI? |
|--------|------------------|-----------|
| **Latency** | Time from end of user speech to first agent audio, vs the per-turn budget. | Yes (hard) |
| **Repetition** | Similarity of each agent reply to every earlier reply; flags echoes. | Yes (hard) |
| **Naturalness** | 0-100 human-vs-robotic score from an LLM judge. | Warning by default; `--fail-on-naturalness` to gate |

Naturalness is a model judgement, so it is non-deterministic in real mode. It
is a warning by default on purpose: a harness that fails your build on a fuzzy
score is a harness teams rip out. Opt in with `--fail-on-naturalness` when you
want it enforced.

---

## Mock mode vs real mode

**Mock mode (default)** runs everything in-memory and deterministically. No
phone, no keys, no network. This is what CI runs, and it is the fully verified
path in v0.1.

**Real mode (`--real`)** places an actual call:

- **Twilio** originates the outbound call and streams audio.
- **Sarvam AI** does STT + TTS for Hindi / Kannada / Telugu / Tamil.
- **Groq** scores naturalness (free tier is plenty).

Real mode has two parts:

1. **The media server** (`voxharness serve`) — a WebSocket server Twilio's
   Media Streams connects to during the call. It plays each user turn's audio
   into the call, runs energy-based voice-activity detection to catch the exact
   moment the agent starts speaking (real time-to-first-token), collects the
   agent's audio, and transcribes it. It must be reachable at a public
   `wss://` URL, so it needs hosting. A live instance runs on Render at
   `wss://voxharness.onrender.com/media`. See [DEPLOY.md](DEPLOY.md) for deploy
   details (Render free tier or Railway).
2. **`voxharness dial --real`** — originates the Twilio call pointing at your
   deployed media server, then polls it for the scorecard.

```bash
export VOXHARNESS_PUBLIC_WS_URL=wss://voxharness.onrender.com/media
export TWILIO_ACCOUNT_SID=... TWILIO_AUTH_TOKEN=... TWILIO_FROM_NUMBER=+1XXXXXXXXXX
voxharness dial --real --number +91XXXXXXXXXX --scenario examples/basic-hindi-kyc.yaml
```

> **What is verified:** the full media pipeline — Twilio wire protocol, mu-law
> codec, VAD, latency measurement, transcription hand-off, and scoring — is
> exercised end to end by an in-process server test with a simulated Twilio
> client (`tests/test_media_server.py`), so it runs in CI with no phone and no
> keys. A live call additionally needs a deployed server, Sarvam/Groq keys, and
> a real agent number to dial. voxharness never reports a measurement it did
> not take: a no-response turn fails, it is never given a fake latency.

---

## Use in CI (GitHub Actions)

voxharness runs on every push out of the box via [`.github/workflows/ci.yml`](.github/workflows/ci.yml):
it runs the test suite and then the mock smoke scenario, failing the build on a
non-zero scorecard. To gate a real voice regression, add your credentials as
repository secrets and swap the smoke step for `--real`.

```yaml
- name: voxharness smoke
  run: voxharness dial --scenario examples/english-smoke.yaml --mock
```

---

## Architecture

Everything hangs off one seam: `AgentConnection.send_user_utterance(text, lang)
-> AgentResponse{transcript, latency_ms}`. The runner speaks each turn and
collects replies; it never knows whether it is talking to a real phone or a
mock. Metrics are pure functions over the collected turns, so they are fast and
impossible to make flaky.

**Mock mode** (local, keyless):

```
scenario.yaml ─▶ runner ─▶ MockAgentConnection ─▶ replies
                    │
                    ├─▶ latency / repetition / naturalness ─▶ scorecard ─▶ exit code
```

**Real mode** (over the phone):

```
dial --real ─▶ Twilio call ──(Media Streams wss)──▶ media server
                                                       │  play TTS (Sarvam) into call
                                                       │  VAD ─▶ time-to-first-token
                                                       │  collect agent audio ─▶ STT (Sarvam)
                                                       ▼
                                       CallSession ─▶ metrics + Groq naturalness
                                                       ▼
                                       /results/{callSid} ◀── dial polls ─▶ scorecard
```

The state machine (`media/call_session.py`) is synchronous and transport-free,
so it is unit-tested with synthetic frames; the async server is a thin shell.

---

## Roadmap

- ~~Twilio Media Streams media server~~ ✅ shipped (`voxharness serve`).
- Barge-in / greeting-first agents: measure latency when the agent speaks first.
- DPDP / consent-flow assertions: check the agent captured and logged consent
  before processing personal data, per India's 2026 rules.
- Network-condition injection (packet loss, jitter, codec degradation).
- p50 / p95 latency percentiles across repeated runs.
- More language packs and accent coverage.

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT. See [LICENSE](LICENSE).
