# Deploying the voxharness media server

The media server is the piece that makes `--real` place and measure actual
phone calls. Twilio Media Streams needs to reach it over a public `wss://`
URL, so it has to be hosted.

## Live deployment

A live instance runs on **Render** (free tier):

- Health: <https://voxharness.onrender.com/health>
- Media Streams WebSocket: `wss://voxharness.onrender.com/media`

```bash
export VOXHARNESS_PUBLIC_WS_URL=wss://voxharness.onrender.com/media
```

Render's free tier sleeps after ~15 min idle; warm it with
`curl https://voxharness.onrender.com/health` before dialing.

Deploy your own from the `render.yaml` blueprint: Render dashboard →
New → Blueprint → pick the repo, then set `SARVAM_API_KEY` and `GROQ_API_KEY`
in the service's Environment tab.

## Railway (alternative, paid Hobby plan)

Railway dropped its free tier; a project now needs a paid plan. These steps
still work once a plan is active.

## What the server needs

- **Runtime env vars** (set on the host, never committed):
  - `SARVAM_API_KEY` — STT + TTS
  - `GROQ_API_KEY` — naturalness judge
  - `GROQ_MODEL` — optional, defaults to `llama-3.3-70b-versatile`
  - `VOXHARNESS_STREAM_TOKEN` — shared secret gating `/media` and `/results`.
    **Set this on any public deploy** (Render's blueprint generates one). Use the
    same value in `VOXHARNESS_STREAM_TOKEN` wherever you run `dial --real`.
    Without it, both endpoints are unauthenticated: anyone with the URL can spend
    your Sarvam/Groq credits and read call transcripts.
  - `PORT` — injected automatically by the host (Render and Railway both set it);
    the server reads it.
- Twilio credentials are **not** needed on the server. They live wherever you
  run `voxharness dial --real` (your laptop or CI), which originates the call.

The server boots and serves `/health` even without keys; a real call without
them is recorded as an error rather than crashing the server.

## Deploy to Railway (CLI)

```bash
# one-time, interactive (opens a browser)
railway login

# from the repo root
railway init            # create a new project, or `railway link` to an existing one
railway up              # build with Nixpacks (pip install .[real]) and deploy
railway variables --set SARVAM_API_KEY=... --set GROQ_API_KEY=...
railway domain          # generate the public domain
```

`railway.json` already pins the build (`pip install .[real]`), the start command
(`voxharness serve`), and the health check (`/health`).

Once you have the domain (e.g. `voxharness-production.up.railway.app`), your
media server WebSocket URL is:

```
wss://voxharness-production.up.railway.app/media
```

## Point voxharness at it

```bash
export VOXHARNESS_PUBLIC_WS_URL=wss://voxharness-production.up.railway.app/media
export TWILIO_ACCOUNT_SID=...
export TWILIO_AUTH_TOKEN=...
export TWILIO_FROM_NUMBER=+1XXXXXXXXXX

voxharness dial --real --number +91XXXXXXXXXX --scenario examples/basic-hindi-kyc.yaml
```

`dial --real` originates the Twilio call with a `<Connect><Stream>` pointing at
your server, passing the scenario as a stream parameter. The server drives the
turns, measures real time-to-first-token, transcribes each agent reply, scores
it, and exposes the result at `/results/{callSid}`, which `dial` polls and
prints.

## Run the server locally (for development)

```bash
pip install -e ".[real]"
SARVAM_API_KEY=... GROQ_API_KEY=... voxharness serve --port 8080
# expose it with a tunnel so Twilio can reach it:
#   ngrok http 8080   ->  wss://<id>.ngrok.app/media
```
