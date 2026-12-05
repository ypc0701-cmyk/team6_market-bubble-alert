"""Unit tests for the Finnhub news extractor. No network, no GCP.
Run from the repo root: python -m pytest extractor/test_news.py -q"""
from datetime import date

import pytest

import extractor.news as nx


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(nx.time, "sleep", lambda s: None)


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


class FakeSession:
    """Serves items per (symbol, from, to) from a function; records every call."""
    def __init__(self, serve):
        self.serve, self.calls = serve, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, params=None, timeout=None):
        self.calls.append((params["symbol"], params["from"], params["to"]))
        return self.serve(params)


def item(i, ts, headline="h"):
    return {"id": i, "datetime": ts, "headline": headline, "summary": "s", "source": "Reuters",
            "url": f"https://x/{i}", "category": "company", "related": "NVDA", "image": ""}


def test_windows_cover_range_without_gaps():
    w = nx.windows(date(2026, 1, 1), date(2026, 1, 20), days=7)
    assert w == [(date(2026, 1, 1), date(2026, 1, 7)), (date(2026, 1, 8), date(2026, 1, 14)),
                 (date(2026, 1, 15), date(2026, 1, 20))]


def test_full_window_is_split(monkeypatch):
    monkeypatch.setattr(nx, "SPLIT_AT", 3)
    # 3 items for any window longer than a day looks capped; single days return 1 item
    s = FakeSession(lambda p: Resp(200, [item(1, 1), item(2, 1), item(3, 1)]
                                   if p["from"] != p["to"] else [item(9, 1)]))
    out = nx.fetch_window(s, "NVDA", date(2026, 1, 1), date(2026, 1, 4), "k")
    assert len(out) == 4                        # four single days, one item each
    assert ("NVDA", "2026-01-01", "2026-01-01") in s.calls


def test_429_is_retried():
    replies = iter([Resp(429, {"error": "limit"}), Resp(200, [item(1, 1)])])
    s = FakeSession(lambda p: next(replies))
    assert len(nx.call(s, "NVDA", date(2026, 1, 1), date(2026, 1, 2), "k")) == 1
    assert len(s.calls) == 2


def test_to_frame_cleans_and_uses_new_york_date():
    jan2_0300_utc = 1767322800                  # 2026-01-02 03:00 UTC = Jan 1, 22:00 in New York
    items = {"NVDA": [item(1, jan2_0300_utc), item(1, jan2_0300_utc),    # duplicate id
                      item(2, jan2_0300_utc, headline="  "),             # blank headline
                      item(3, 0),                                        # no time
                      item(4, 1798761600)],                              # 2027, out of range
             "CRWV": [item(1, jan2_0300_utc)]}                           # same id, other ticker
    df = nx.to_frame(items, date(2026, 1, 1), date(2026, 1, 31), "run1")
    assert sorted(zip(df["ticker"], df["news_id"])) == [("CRWV", 1), ("NVDA", 1)]
    assert set(df["published_date"]) == {date(2026, 1, 1)}
    assert list(df.columns) == nx.COLS


def test_failed_ticker_is_not_deleted(monkeypatch):
    def serve(p):
        return Resp(403, "no access") if p["symbol"] == "SPCX" else Resp(200, [item(1, 1767322800)])
    monkeypatch.setattr(nx.requests, "Session", lambda: FakeSession(serve))
    df, ok = nx.fetch(date(2026, 1, 1), date(2026, 1, 3), "r", tickers=["NVDA", "SPCX"], key="k")
    assert ok == ["NVDA"]
    assert set(df["ticker"]) == {"NVDA"}


class FakeBQ:
    """Records SQL, created and deleted tables. fail_load=True makes the staging load fail."""
    def __init__(self, fail_load=False):
        self.sql, self.created, self.deleted, self.loads, self.fail_load = [], [], [], [], fail_load

    def create_table(self, table, exists_ok=False):
        self.created.append(table.table_id)

    def delete_table(self, table_id, not_found_ok=False):
        self.deleted.append(table_id)

    def query(self, sql, job_config=None):
        self.sql.append((sql, job_config))
        return type("J", (), {"result": lambda self: [[0]]})()

    def load_table_from_uri(self, uri, table_id, job_config=None):
        self.loads.append(table_id)
        if self.fail_load:
            raise RuntimeError("load failed")
        return type("J", (), {"result": lambda self: None})()


def test_replace_is_one_scoped_transaction(monkeypatch):
    bq = FakeBQ()
    monkeypatch.setattr(nx.bigquery, "Client", lambda **k: bq)
    nx.to_bigquery("gs://b/x.parquet", date(2026, 1, 1), date(2026, 1, 7), ["NVDA", "CRWV"],
                   table_id="p.raw.news_items")
    stage = bq.loads[0]
    assert stage.startswith("p.raw.news_items__stage_")          # loaded into staging, not target
    sql, cfg = bq.sql[0]
    assert sql.startswith("BEGIN TRANSACTION;") and sql.rstrip().endswith("COMMIT TRANSACTION;")
    assert "published_date BETWEEN @start AND @end" in sql and "ticker IN UNNEST(@tickers)" in sql
    assert f"FROM `{stage}`" in sql
    params = {p.name: p for p in cfg.query_parameters}
    assert params["tickers"].values == ["CRWV", "NVDA"]
    assert bq.deleted == [stage]                                   # staging dropped


def test_failed_load_deletes_nothing(monkeypatch):
    bq = FakeBQ(fail_load=True)
    monkeypatch.setattr(nx.bigquery, "Client", lambda **k: bq)
    with pytest.raises(RuntimeError):
        nx.to_bigquery("gs://b/x.parquet", date(2026, 1, 1), date(2026, 1, 7), ["NVDA"],
                       table_id="p.raw.news_items")
    assert bq.sql == []                                            # no DELETE ever ran
    assert len(bq.deleted) == 1                                    # staging still cleaned up
