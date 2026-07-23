import json

from voxharness.drivers.mock import MockAgentConnection, MockNaturalnessJudge
from voxharness.runner import run_scenario
from voxharness.scenario import parse_scenario
from voxharness.scorecard import exit_code, passed_overall, render_json, render_text

SCEN = {
    "name": "t",
    "language": "english",
    "turns": [
        {"speak": "hi", "expect_response_within_ms": 1400, "expect_no_repetition": True},
        {"speak": "bye", "expect_response_within_ms": 1400, "expect_no_repetition": True},
    ],
}


def _clean_result():
    return run_scenario(parse_scenario(dict(SCEN)), MockAgentConnection(), MockNaturalnessJudge())


def test_clean_exit_code_zero():
    result = _clean_result()
    assert exit_code(result) == 0
    assert passed_overall(result)


def test_latency_breach_exit_code_one():
    result = run_scenario(
        parse_scenario(dict(SCEN)), MockAgentConnection(force_latency_ms=3000), MockNaturalnessJudge()
    )
    assert exit_code(result) == 1


def test_render_text_contains_scenario_name():
    text = render_text(_clean_result())
    assert "english-smoke" not in text  # scenario is named 't'
    assert "voxharness scorecard" in text
    assert "OVERALL" in text


def test_render_json_is_valid_and_complete():
    payload = json.loads(render_json(_clean_result()))
    assert payload["scenario"] == "t"
    assert payload["overall_passed"] is True
    assert len(payload["turns"]) == 2
    assert "latency_ms" in payload["turns"][0]


def test_fail_on_naturalness_gates_when_requested():
    # robotic agent: naturalness low. Without the flag naturalness is a warning,
    # but the identical robotic replies also trip repetition -> hard fail anyway.
    # Use a single-turn scenario so repetition cannot trigger, isolating the flag.
    single = {
        "name": "t",
        "language": "english",
        "turns": [{"speak": "hi", "expect_response_within_ms": 1400}],
    }
    result = run_scenario(parse_scenario(single), MockAgentConnection(robotic=True), MockNaturalnessJudge())
    assert result.hard_passed  # no latency/repetition problem on one turn
    assert passed_overall(result, fail_on_naturalness=False) is True
    assert passed_overall(result, fail_on_naturalness=True) is False
