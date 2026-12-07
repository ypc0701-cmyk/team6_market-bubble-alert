"""Tests for extractor/phase3_batches.py (no Airflow, no network)."""
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from extractor.phase3_batches import env_int, run_batches, run_date_from_events, selected_count


def fake_run(counts, fail_on=None):
    """subprocess.run stand-in: call i prints SELECTED: counts[i]; exits 1 on call `fail_on`."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        i = len(calls)
        if i == fail_on:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")
        return SimpleNamespace(returncode=0, stdout=f"SOURCE: x\nSELECTED: {counts[i - 1]}\n", stderr="")

    return run, calls


def test_selected_count_reads_both_runner_formats():
    assert selected_count("TARGET EXISTS: True\nSELECTED: 50\nGEMINI CANDIDATES: 12\n") == 50
    assert selected_count("MODEL: m\nSELECTED CHUNKS: 7\n") == 7
    with pytest.raises(ValueError):
        selected_count("no count here")


def test_stops_when_a_batch_is_short():
    run, calls = fake_run([50, 50, 12, 50])
    assert run_batches(["r.py"], batch_size=50, max_batches=10, env={}, cwd=".", run=run) == (3, 112, True)
    assert len(calls) == 3


def test_stops_at_budget():
    run, calls = fake_run([50] * 9)
    assert run_batches(["r.py"], batch_size=50, max_batches=4, env={}, cwd=".", run=run) == (4, 200, False)
    assert len(calls) == 4


def test_nothing_to_do_is_one_call():
    run, calls = fake_run([0])
    assert run_batches(["r.py"], batch_size=50, max_batches=10, env={}, cwd=".", run=run) == (1, 0, True)


def test_failure_raises():
    run, _ = fake_run([50, 50], fail_on=2)
    with pytest.raises(RuntimeError, match="call 2"):
        run_batches(["r.py"], batch_size=50, max_batches=10, env={}, cwd=".", run=run)


def test_run_date_from_events():
    fallback = date(2026, 12, 7)
    assert run_date_from_events(None, fallback) == "2026-12-07"
    ev = {"a": [SimpleNamespace(extra={"run_date": "2026-12-04"}, timestamp=None),
                SimpleNamespace(extra={}, timestamp=datetime(2026, 11, 27, 22, tzinfo=timezone.utc))]}
    assert run_date_from_events(ev, fallback) == "2026-12-04"


def test_env_int(monkeypatch):
    monkeypatch.delenv("X_BATCHES", raising=False)
    assert env_int("X_BATCHES", 4) == 4
    monkeypatch.setenv("X_BATCHES", "12")
    assert env_int("X_BATCHES", 4) == 12
    monkeypatch.setenv("X_BATCHES", "0")
    with pytest.raises(ValueError):
        env_int("X_BATCHES", 4)
