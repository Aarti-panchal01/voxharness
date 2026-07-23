from voxharness.metrics.latency import evaluate_latency
from voxharness.metrics.naturalness import evaluate_naturalness
from voxharness.metrics.repetition import detect_repetition, normalize, similarity


# --- latency ---------------------------------------------------------------

def test_latency_pass_and_headroom():
    r = evaluate_latency(900, 1400)
    assert r.passed
    assert r.headroom_ms == 500


def test_latency_fail_over_budget():
    r = evaluate_latency(1600, 1400)
    assert not r.passed
    assert r.headroom_ms == -200


def test_latency_exactly_on_budget_passes():
    assert evaluate_latency(1400, 1400).passed


# --- repetition ------------------------------------------------------------

def test_normalize_strips_punct_and_case():
    assert normalize("Aapka Naam?") == "aapka naam"


def test_similarity_identical():
    assert similarity("aapka naam", "Aapka naam?") == 1.0


def test_detect_repetition_flags_repeat():
    res = detect_repetition(
        ["What is your name?", "Thanks.", "What is your name?"], threshold=0.85
    )
    assert res.has_repetition
    hit = res.hits[0]
    assert hit.turn_index == 2
    assert hit.earlier_turn_index == 0


def test_detect_repetition_clean():
    res = detect_repetition(["Hello there", "Sure, one moment", "All done"], threshold=0.85)
    assert not res.has_repetition


# --- naturalness -----------------------------------------------------------

def test_naturalness_pass():
    assert evaluate_naturalness(90, 70).passed


def test_naturalness_fail():
    assert not evaluate_naturalness(40, 70).passed
