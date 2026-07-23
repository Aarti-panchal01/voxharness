"""Command-line entry point.

    voxharness dial --number +91XXXXXXXXXX --scenario examples/basic-hindi-kyc.yaml

By default this runs against mock drivers so it works with zero setup. Pass
``--real`` (and provide credentials in the environment) to place an actual
phone call.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .runner import run_scenario
from .scenario import ScenarioError, load_scenario
from .scorecard import exit_code, render_json, render_text


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voxharness",
        description="CI harness that tests voice AI agents over real phone calls.",
    )
    parser.add_argument("--version", action="version", version=f"voxharness {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    dial = sub.add_parser("dial", help="place a call and score the agent against a scenario")
    dial.add_argument("--number", help="agent phone number to dial, e.g. +9198XXXXXXXX")
    dial.add_argument("--scenario", required=True, help="path to a scenario YAML file")
    dial.add_argument(
        "--mock",
        action="store_true",
        help="force mock drivers (default when no --real and no credentials)",
    )
    dial.add_argument(
        "--real",
        action="store_true",
        help="place a real call via <driver> + Sarvam + Groq (requires credentials)",
    )
    dial.add_argument(
        "--driver",
        choices=("twilio", "dial"),
        default=os.environ.get("VOXHARNESS_DRIVER", "twilio"),
        help="telephony backend for --real (default: twilio, or $VOXHARNESS_DRIVER)",
    )
    dial.add_argument("--language", help="override the scenario language")
    dial.add_argument(
        "--server-url",
        help="media server wss:// URL for --real (default: $VOXHARNESS_PUBLIC_WS_URL)",
    )
    dial.add_argument(
        "--fail-on-naturalness",
        action="store_true",
        help="treat a low naturalness score as a build failure (default: warning)",
    )
    dial.add_argument("--json", action="store_true", help="emit the scorecard as JSON")
    dial.set_defaults(func=_cmd_dial)

    serve = sub.add_parser("serve", help="run the Twilio Media Streams media server")
    serve.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    serve.add_argument("--port", type=int, default=None, help="default: $PORT or 8080")
    serve.set_defaults(func=_cmd_serve)
    return parser


# Per-driver credential requirements. Sarvam + Groq are always needed (STT/TTS/
# judge); the telephony vars depend on which backend places the call.
_DRIVER_ENV = {
    "twilio": ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER"),
    "dial": ("DIAL_API_KEY", "DIAL_FROM_NUMBER"),
}


def _required_env(driver: str) -> tuple[str, ...]:
    return _DRIVER_ENV[driver] + ("SARVAM_API_KEY", "GROQ_API_KEY")


def _has_real_credentials(driver: str) -> bool:
    return all(os.environ.get(k) for k in _required_env(driver))


def _cmd_dial(args: argparse.Namespace) -> int:
    try:
        scenario = load_scenario(args.scenario)
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.language:
        scenario.language = args.language.strip().lower()

    use_real = args.real and not args.mock
    if use_real:
        return _dial_real(args, scenario)
    return _dial_mock(args, scenario)


def _dial_mock(args, scenario) -> int:
    from .drivers.mock import MockAgentConnection, MockNaturalnessJudge

    # In --json mode stdout must be pure JSON, so banners go to stderr.
    banner = sys.stderr if args.json else sys.stdout
    print(f"voxharness {__version__}  ::  mode=mock  scenario={scenario.name}", file=banner)
    print("(mock mode: no call placed. Pass --real with credentials to dial for real.)", file=banner)

    result = run_scenario(scenario, MockAgentConnection(), MockNaturalnessJudge())
    if args.json:
        print(render_json(result, fail_on_naturalness=args.fail_on_naturalness))
    else:
        print(render_text(result, fail_on_naturalness=args.fail_on_naturalness))
    return exit_code(result, fail_on_naturalness=args.fail_on_naturalness)


def _dial_real(args, scenario) -> int:
    from .scorecard import render_text_from_payload

    driver = args.driver
    if driver == "dial":
        from .media.dial_call import run_real_call
    else:
        from .media.twilio_call import run_real_call

    if not _has_real_credentials(driver):
        need = ", ".join(_required_env(driver))
        print(f"error: --real --driver {driver} needs {need} in the environment.", file=sys.stderr)
        return 2
    if not args.number:
        print("error: --real requires --number to dial", file=sys.stderr)
        return 2
    ws_url = args.server_url or os.environ.get("VOXHARNESS_PUBLIC_WS_URL")
    if not ws_url:
        example = "wss://your-app.up.railway.app" + ("/dial/media" if driver == "dial" else "/media")
        print(
            "error: --real needs a media server URL via --server-url or "
            f"$VOXHARNESS_PUBLIC_WS_URL (e.g. {example})",
            file=sys.stderr,
        )
        return 2

    banner = sys.stderr if args.json else sys.stdout
    label = "Dial" if driver == "dial" else "Twilio"
    print(
        f"voxharness {__version__}  ::  mode=real ({label} + Sarvam + Groq)  scenario={scenario.name}",
        file=banner,
    )
    print(f"dialing {args.number} via media server {ws_url} ...", file=banner)
    try:
        payload = run_real_call(scenario, args.number, ws_url)
    except Exception as exc:  # noqa: BLE001 - surface the failure, do not fake a score
        print(f"error: real call failed: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(render_text_from_payload(payload, fail_on_naturalness=args.fail_on_naturalness))

    if args.fail_on_naturalness:
        return 0 if (payload["hard_passed"] and payload["naturalness_passed"]) else 1
    return 0 if payload["overall_passed"] else 1


def _cmd_serve(args) -> int:
    from .media.server import serve

    serve(host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
