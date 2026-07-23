import os

import pytest

from voxharness.scenario import (
    DEFAULT_LATENCY_BUDGET_MS,
    ScenarioError,
    load_scenario,
    parse_scenario,
)

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")


def test_parse_minimal_valid():
    s = parse_scenario(
        {
            "name": "t",
            "language": "hindi",
            "turns": [{"speak": "hello", "expect_response_within_ms": 1400}],
        }
    )
    assert s.name == "t"
    assert s.language == "hindi"
    assert len(s.turns) == 1
    assert s.turns[0].expect_response_within_ms == 1400


def test_language_lowercased():
    s = parse_scenario({"name": "t", "language": "Hindi", "turns": [{"speak": "x"}]})
    assert s.language == "hindi"


def test_budget_falls_back_to_default():
    s = parse_scenario({"name": "t", "language": "english", "turns": [{"speak": "x"}]})
    assert s.budget_for(s.turns[0]) == DEFAULT_LATENCY_BUDGET_MS


def test_missing_name_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario({"language": "english", "turns": [{"speak": "x"}]})


def test_empty_turns_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario({"name": "t", "language": "english", "turns": []})


def test_turn_without_speak_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario({"name": "t", "language": "english", "turns": [{"foo": "bar"}]})


def test_negative_budget_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario(
            {
                "name": "t",
                "language": "english",
                "turns": [{"speak": "x", "expect_response_within_ms": -5}],
            }
        )


def test_bad_repetition_threshold_rejected():
    with pytest.raises(ScenarioError):
        parse_scenario(
            {"name": "t", "language": "english", "turns": [{"speak": "x"}], "repetition_threshold": 2}
        )


@pytest.mark.parametrize(
    "fname",
    ["basic-hindi-kyc.yaml", "kannada-account-close.yaml", "english-smoke.yaml"],
)
def test_bundled_examples_load(fname):
    s = load_scenario(os.path.join(EXAMPLES, fname))
    assert s.turns
    assert s.name


def test_load_missing_file():
    with pytest.raises(ScenarioError):
        load_scenario("does-not-exist.yaml")
