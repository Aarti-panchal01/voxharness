"""Command-line entry point.

    voxharness dial --number +91XXXXXXXXXX --scenario examples/basic-hindi-kyc.yaml

By default this runs against mock drivers so it works with zero setup. Pass
``--real`` (and provide credentials in the environment) to place an actual
phone call.
"""

from __future__ import annotations

import argparse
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
        help="place a real call via Twilio + Sarvam + Groq (requires credentials)",
    )
    dial.add_argument("--language", help="override the scenario language")
    dial.add_argument(
        "--fail-on-naturalness",
        action="store_true",
        help="treat a low naturalness score as a build failure (default: warning)",
    )
    dial.add_argument("--json", action="store_true", help="emit the scorecard as JSON")
    dial.set_defaults(func=_cmd_dial)
    return parser


def _has_real_credentials() -> bool:
    required = ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "SARVAM_API_KEY", "GROQ_API_KEY")
    return all(os.environ.get(k) for k in required)


def _cmd_dial(args: argparse.Namespace) -> int:
    try:
        scenario = load_scenario(args.scenario)
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.language:
        scenario.language = args.language.strip().lower()

    use_real = args.real and not args.mock
    if use_real and not _has_real_credentials():
        print(
            "error: --real needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, "
            "SARVAM_API_KEY and GROQ_API_KEY in the environment.",
            file=sys.stderr,
        )
        return 2

    if use_real:
        if not args.number:
            print("error: --real requires --number to dial", file=sys.stderr)
            return 2
        connection, judge = _build_real_drivers(args.number, scenario.language)
        mode = "real (Twilio + Sarvam + Groq)"
    else:
        from .drivers.mock import MockAgentConnection, MockNaturalnessJudge

        connection = MockAgentConnection()
        judge = MockNaturalnessJudge()
        mode = "mock"

    print(f"voxharness {__version__}  ::  mode={mode}  scenario={scenario.name}")
    if not use_real:
        print("(mock mode: no call placed. Pass --real with credentials to dial for real.)")

    result = run_scenario(scenario, connection, judge)

    if args.json:
        print(render_json(result, fail_on_naturalness=args.fail_on_naturalness))
    else:
        print(render_text(result, fail_on_naturalness=args.fail_on_naturalness))

    return exit_code(result, fail_on_naturalness=args.fail_on_naturalness)


def _build_real_drivers(number: str, language: str):
    # Imported lazily so the mock path never needs the optional deps installed.
    from .drivers.groq import GroqNaturalnessJudge
    from .drivers.twilio_driver import TwilioAgentConnection

    connection = TwilioAgentConnection(agent_number=number)
    judge = GroqNaturalnessJudge()
    return connection, judge


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
