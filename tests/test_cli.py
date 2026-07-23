import json
import os

from voxharness.cli import main

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "examples")


def test_dial_mock_smoke_returns_zero(capsys):
    code = main(["dial", "--scenario", os.path.join(EXAMPLES, "english-smoke.yaml"), "--mock"])
    out = capsys.readouterr().out
    assert code == 0
    assert "mode=mock" in out
    assert "OVERALL: PASS" in out


def test_dial_mock_json_output(capsys):
    code = main(
        ["dial", "--scenario", os.path.join(EXAMPLES, "basic-hindi-kyc.yaml"), "--mock", "--json"]
    )
    out = capsys.readouterr().out
    assert code == 0
    # the JSON block is the tail of stdout
    payload = json.loads(out[out.index("{") :])
    assert payload["scenario"] == "basic-hindi-kyc"
    assert payload["language"] == "hindi"


def test_dial_bad_scenario_returns_two(capsys):
    code = main(["dial", "--scenario", "nope.yaml", "--mock"])
    assert code == 2


def test_real_without_credentials_errors(capsys, monkeypatch):
    for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "SARVAM_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    code = main(
        ["dial", "--scenario", os.path.join(EXAMPLES, "english-smoke.yaml"), "--real", "--number", "+910000000000"]
    )
    assert code == 2
