# test_fuzz_telemetry.py
from fuzz_telemetry_harness import run_fuzz


def test_fuzz_seed_reproducibility():
    a = run_fuzz(seed=4242, iterations=250)
    b = run_fuzz(seed=4242, iterations=250)
    assert a == b


def test_fuzz_clock_skew_and_fragment_invariants():
    stats = run_fuzz(seed=9001, iterations=400)
    assert stats["blobs_assembled"] > 0
    assert stats["records_inserted"] > 0
    assert stats["records_quarantined"] > 0
    assert stats["stale_clock_flagged"] > 0
