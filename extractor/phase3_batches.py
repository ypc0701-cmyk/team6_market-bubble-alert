"""Helpers for the Phase 3 weekly DAG (dags/phase3_weekly.py). No Airflow imports, so they test anywhere.

The Lane 2 runners (training/run_news_tagging.py, training/run_filing_embeddings.py) handle at most
50 items per call and skip items already done. run_batches() calls one of them again and again until a
call selects fewer than a full batch (nothing left) or a batch budget is used up.
"""
import os
import re
import subprocess
import sys

SELECTED_RE = re.compile(r"^SELECTED(?: CHUNKS)?: (\d+)\s*$", re.MULTILINE)


def selected_count(stdout):
    """Number of items the runner picked, from its 'SELECTED: n' or 'SELECTED CHUNKS: n' line."""
    m = SELECTED_RE.search(stdout or "")
    if m is None:
        raise ValueError("runner output has no SELECTED line")
    return int(m.group(1))


def run_batches(args, *, batch_size, max_batches, env, cwd, run=subprocess.run):
    """Run `python <args>` until a call selects < batch_size items, or max_batches calls.

    Returns (calls, items_selected, finished). finished is False when the budget ran out
    with work possibly left; the next weekly run picks up from there.
    Any non-zero exit stops the loop and raises, so Airflow retries and Slack alerts.
    """
    total = 0
    for call in range(1, max_batches + 1):
        proc = run([sys.executable, *args], cwd=cwd, env=env, capture_output=True, text=True)
        print(proc.stdout, flush=True)
        if proc.stderr:
            print(proc.stderr, file=sys.stderr, flush=True)
        if proc.returncode != 0:
            raise RuntimeError(f"{args[0]} failed on call {call} (exit {proc.returncode})")
        n = selected_count(proc.stdout)
        total += n
        if n < batch_size:
            return call, total, True
    return max_batches, total, False


def run_date_from_events(events, fallback):
    """Market date (ISO string) carried by the triggering asset events' extra["run_date"].

    Falls back to the event timestamp's date, then to `fallback` (a date). Latest date wins.
    """
    dates = []
    for evs in (events or {}).values():
        for e in evs:
            extra = getattr(e, "extra", None) or {}
            if extra.get("run_date"):
                dates.append(str(extra["run_date"]))
            elif getattr(e, "timestamp", None) is not None:
                dates.append(e.timestamp.date().isoformat())
    return max(dates) if dates else fallback.isoformat()


def env_int(name, default):
    """Positive int from an env var (a knob on the deployment), else default."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = int(raw)
    if value < 1:
        raise ValueError(f"{name} must be >= 1")
    return value
