"""Tests for the weekly DAG's Friday check. Needs Airflow installed (skipped otherwise).
Run from the repo root: python -m pytest extractor/test_weekly_gate.py -q"""
import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("airflow")
spec = importlib.util.spec_from_file_location(
    "weekly", Path(__file__).resolve().parents[1] / "dags" / "lane2_phase2_weekly.py")
weekly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weekly)


class Ev:
    def __init__(self, extra=None, ts=None):
        self.extra, self.timestamp = extra, ts


def test_uses_run_date_from_the_signal_not_the_clock():
    # Friday's prices finished after midnight UTC (Saturday): still a Friday run.
    events = {"prices_daily_done": [Ev({"run_date": "2026-12-04"}, datetime(2026, 12, 5, 0, 30, tzinfo=timezone.utc))]}
    d = date.fromisoformat(weekly.run_date_from_events(events, date(2026, 12, 5)))
    assert d.isoweekday() == 5


def test_old_events_fall_back_to_timestamp_then_clock():
    events = {"a": [Ev({}, datetime(2026, 12, 3, 22, 5, tzinfo=timezone.utc))]}
    assert weekly.run_date_from_events(events, date(2026, 12, 9)) == "2026-12-03"
    assert weekly.run_date_from_events({}, date(2026, 12, 9)) == "2026-12-09"
    assert weekly.run_date_from_events(None, date(2026, 12, 9)) == "2026-12-09"


def test_latest_date_wins_when_several_events_queue_up():
    events = {"a": [Ev({"run_date": "2026-12-03"}), Ev({"run_date": "2026-12-04"})]}
    assert weekly.run_date_from_events(events, date(2026, 12, 1)) == "2026-12-04"
