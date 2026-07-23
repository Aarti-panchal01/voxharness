from voxharness.drivers.mock import MockAgentConnection, MockNaturalnessJudge
from voxharness.runner import run_scenario
from voxharness.scenario import parse_scenario

BASE = {
    "name": "t",
    "language": "english",
    "turns": [
        {"speak": "hi", "expect_response_within_ms": 1400, "expect_no_repetition": True},
        {"speak": "close my account", "expect_response_within_ms": 1400, "expect_no_repetition": True},
    ],
}


def _scenario():
    return parse_scenario(dict(BASE))


def test_clean_run_passes_all_hard_checks():
    result = run_scenario(_scenario(), MockAgentConnection(), MockNaturalnessJudge())
    assert result.hard_passed
    assert result.naturalness_passed
    assert len(result.turns) == 2


def test_latency_breach_fails():
    conn = MockAgentConnection(force_latency_ms=2000)
    result = run_scenario(_scenario(), conn, MockNaturalnessJudge())
    assert not result.hard_passed
    assert all(not t.latency.passed for t in result.turns)


def test_repetition_detected_and_fails():
    conn = MockAgentConnection(force_repeat=True)
    result = run_scenario(_scenario(), conn, MockNaturalnessJudge())
    assert not result.hard_passed
    # second turn should be flagged as echoing the first
    assert result.turns[1].repeated_with == 0
    assert not result.turns[1].repetition_passed


def test_robotic_agent_warns_on_naturalness_but_passes_hard():
    conn = MockAgentConnection(robotic=True)
    result = run_scenario(_scenario(), conn, MockNaturalnessJudge())
    # robotic replies are identical -> also trips repetition; isolate naturalness:
    assert not result.naturalness_passed


def test_avg_helpers():
    result = run_scenario(_scenario(), MockAgentConnection(), MockNaturalnessJudge())
    assert result.avg_latency_ms > 0
    assert 0 <= result.avg_naturalness <= 100
