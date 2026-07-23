"""Scorecard — turn a RunResult into something a human reads and CI acts on.

Two outputs: a plain-text table for the terminal / PR logs, and an exit code.
Exit code is the contract with CI: 0 means every hard check passed, non-zero
means a real regression. Naturalness only affects the exit code when the
caller explicitly opts in.
"""

from __future__ import annotations

import json

from .runner import RunResult

_GREEN = "PASS"
_RED = "FAIL"
_WARN = "WARN"


def _mark(passed: bool) -> str:
    return _GREEN if passed else _RED


def render_text(result: RunResult, fail_on_naturalness: bool = False) -> str:
    s = result.scenario
    lines: list[str] = []
    lines.append("=" * 68)
    lines.append(f"  voxharness scorecard  ::  {s.name}  ({s.language})")
    lines.append("=" * 68)

    for t in result.turns:
        lines.append("")
        lines.append(f"  Turn {t.index + 1}  user: {t.user_text}")
        lines.append(f"           agent: {t.agent_transcript}")

        lat = t.latency
        lines.append(
            f"    latency      {_mark(lat.passed)}  "
            f"{lat.latency_ms:.0f}ms / {lat.budget_ms}ms budget "
            f"({lat.headroom_ms:+.0f}ms)"
        )

        if t.expect_no_repetition:
            if t.repeated_with is None:
                lines.append(f"    repetition   {_GREEN}  no earlier turn echoed")
            else:
                lines.append(
                    f"    repetition   {_RED}  echoes turn {t.repeated_with + 1}"
                )

        nat = t.naturalness
        nat_mark = _mark(nat.passed) if fail_on_naturalness else (
            _GREEN if nat.passed else _WARN
        )
        lines.append(
            f"    naturalness  {nat_mark}  {nat.score:.0f}/100 (min {nat.minimum:.0f})"
        )

    lines.append("")
    lines.append("-" * 68)
    lines.append(
        f"  avg latency: {result.avg_latency_ms:.0f}ms   "
        f"avg naturalness: {result.avg_naturalness:.0f}/100"
    )
    overall = passed_overall(result, fail_on_naturalness)
    lines.append(f"  OVERALL: {_mark(overall)}")
    if not result.naturalness_passed and not fail_on_naturalness:
        lines.append(
            "  note: naturalness below target (warning only; "
            "use --fail-on-naturalness to gate CI on it)"
        )
    lines.append("=" * 68)
    return "\n".join(lines)


def render_json(result: RunResult, fail_on_naturalness: bool = False) -> str:
    s = result.scenario
    payload = {
        "scenario": s.name,
        "language": s.language,
        "overall_passed": passed_overall(result, fail_on_naturalness),
        "hard_passed": result.hard_passed,
        "naturalness_passed": result.naturalness_passed,
        "avg_latency_ms": round(result.avg_latency_ms, 1),
        "avg_naturalness": round(result.avg_naturalness, 1),
        "turns": [
            {
                "index": t.index,
                "user_text": t.user_text,
                "agent_transcript": t.agent_transcript,
                "latency_ms": round(t.latency.latency_ms, 1),
                "latency_budget_ms": t.latency.budget_ms,
                "latency_passed": t.latency.passed,
                "expect_no_repetition": t.expect_no_repetition,
                "repeated_with_turn": t.repeated_with,
                "repetition_passed": t.repetition_passed,
                "naturalness_score": round(t.naturalness.score, 1),
                "naturalness_passed": t.naturalness.passed,
            }
            for t in result.turns
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def render_text_from_payload(payload: dict, fail_on_naturalness: bool = False) -> str:
    """Render a scorecard from the JSON payload (used by --real, where the
    result is computed on the media server and fetched over HTTP)."""
    lines: list[str] = []
    lines.append("=" * 68)
    lines.append(
        f"  voxharness scorecard  ::  {payload['scenario']}  ({payload['language']})"
    )
    lines.append("=" * 68)
    for t in payload["turns"]:
        lines.append("")
        lines.append(f"  Turn {t['index'] + 1}  user: {t['user_text']}")
        lines.append(f"           agent: {t['agent_transcript']}")
        lines.append(
            f"    latency      {_mark(t['latency_passed'])}  "
            f"{t['latency_ms']:.0f}ms / {t['latency_budget_ms']}ms budget"
        )
        if t["expect_no_repetition"]:
            if t["repeated_with_turn"] is None:
                lines.append(f"    repetition   {_GREEN}  no earlier turn echoed")
            else:
                lines.append(
                    f"    repetition   {_RED}  echoes turn {t['repeated_with_turn'] + 1}"
                )
        nat_ok = t["naturalness_passed"]
        nat_mark = _mark(nat_ok) if fail_on_naturalness else (_GREEN if nat_ok else _WARN)
        lines.append(f"    naturalness  {nat_mark}  {t['naturalness_score']:.0f}/100")
    lines.append("")
    lines.append("-" * 68)
    lines.append(
        f"  avg latency: {payload['avg_latency_ms']:.0f}ms   "
        f"avg naturalness: {payload['avg_naturalness']:.0f}/100"
    )
    overall = payload["overall_passed"] if not fail_on_naturalness else (
        payload["hard_passed"] and payload["naturalness_passed"]
    )
    lines.append(f"  OVERALL: {_mark(overall)}")
    lines.append("=" * 68)
    return "\n".join(lines)


def passed_overall(result: RunResult, fail_on_naturalness: bool = False) -> bool:
    ok = result.hard_passed
    if fail_on_naturalness:
        ok = ok and result.naturalness_passed
    return ok


def exit_code(result: RunResult, fail_on_naturalness: bool = False) -> int:
    return 0 if passed_overall(result, fail_on_naturalness) else 1
