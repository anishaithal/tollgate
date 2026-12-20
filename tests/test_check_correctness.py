"""
The load-test correctness checker must catch violations, not just pass.

Rows are (decision start, decision end, allowed) in seconds; a zero-width
interval means the decision time is known exactly.
"""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "check_correctness",
    Path(__file__).resolve().parent.parent / "loadtests" / "check_correctness.py",
)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def at(t, allowed=1, latency=0.0):
    return (t - latency, t, allowed)


# --- token bucket: capacity 10, refill 2/s ---

def test_token_bucket_passes_at_exactly_the_ceiling():
    # 10 at once, then one every 0.5 s: always exactly on the bucket.
    rows = [at(0.0)] * 10 + [at(0.5 * k) for k in range(1, 21)]
    *_, ok, worst = checker.check_token_bucket(rows, 10, 2)
    assert ok and worst == 0


def test_token_bucket_catches_one_extra_request():
    rows = [at(0.0)] * 11
    *_, ok, worst = checker.check_token_bucket(rows, 10, 2)
    assert not ok and worst == 1


def test_token_bucket_catches_refill_overrun():
    rows = [at(0.0)] * 10 + [at(1.0)] * 3          # 1 s refills only 2
    *_, ok, _ = checker.check_token_bucket(rows, 10, 2)
    assert not ok


def test_token_bucket_ignores_rejected_requests():
    rows = [at(0.0)] * 10 + [at(0.0, allowed=0)] * 500
    *_, ok, _ = checker.check_token_bucket(rows, 10, 2)
    assert ok


# --- fixed window: 30 per 60 s ---

def test_fixed_window_allows_a_full_window_on_each_side_of_a_boundary():
    rows = [at(59.0)] * 30 + [at(61.0)] * 30
    *_, ok = checker.check_fixed_window(rows, 30, 60)
    assert ok


def test_fixed_window_catches_31_in_one_window():
    rows = [at(10.0)] * 31
    *_, ok = checker.check_fixed_window(rows, 30, 60)
    assert not ok


# --- sliding window: 5 per 60 s ---

def test_sliding_window_allows_five_more_once_the_first_expire():
    rows = [at(0.0)] * 5 + [at(60.5)] * 5
    *_, ok = checker.check_sliding_window(rows, 5, 60)
    assert ok


def test_sliding_window_catches_six_within_a_window():
    rows = [at(float(t)) for t in range(0, 60, 10)]   # 0, 10, ... 50: six
    _, worst, ok = checker.check_sliding_window(rows, 5, 60)
    assert not ok and worst == 6


def test_sliding_window_does_not_count_uncertain_neighbours():
    # Six requests whose decision times are too uncertain to place in one
    # window together; the checker must not call that a violation.
    rows = [at(0.0)] * 5 + [(59.0, 61.0, 1)]
    *_, ok = checker.check_sliding_window(rows, 5, 60)
    assert ok
