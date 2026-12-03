"""Unit tests for the SEC filings extractor. No network, no GCP.
Run from the repo root: python -m pytest extractor/test_filings.py -q"""
from datetime import date

import pytest

import extractor.filings as fx

SUBS = {"filings": {"recent": {
    "form":            ["8-K",        "10-Q",       "10-K",       "10-Q",       "10-K"],
    "filingDate":      ["2026-11-20", "2026-10-30", "2026-02-01", "2026-07-30", "2025-02-01"],
    "reportDate":      ["2026-11-19", "2026-09-30", "2025-12-31", "2026-06-30", "2024-12-31"],
    "accessionNumber": ["a-1",        "a-2",        "a-3",        "a-4",        "a-5"],
    "primaryDocument": ["x.htm",      "q3.htm",     "k25.htm",    "q2.htm",     "k24.htm"],
}}}

HTML = """<html><body>
<div style="display:none"><ix:header>hidden xbrl junk 12345</ix:header></div>
<p>ACME CORP ANNUAL REPORT</p>
<p><b>Item 1A. Risk Factors</b></p><p>""" + "Demand for GPUs may fall. " * 120 + """</p>
<p><b>Item 7. Management's Discussion and Analysis</b></p><p>""" + "Capex rose sharply. " * 120 + """</p>
</body></html>"""


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(fx.time, "sleep", lambda s: None)


def test_latest_filings_picks_newest_annual_and_quarterly():
    got = fx.latest_filings(SUBS)
    assert [(f["form"], f["accessionNumber"]) for f in got] == [("10-K", "a-3"), ("10-Q", "a-2")]


def test_foreign_filer_uses_20f_and_skips_missing_10q():
    subs = {"filings": {"recent": {"form": ["6-K", "20-F"], "filingDate": ["2026-11-01", "2026-04-01"],
                                   "accessionNumber": ["b-1", "b-2"], "primaryDocument": ["s.htm", "f.htm"]}}}
    assert [f["form"] for f in fx.latest_filings(subs)] == ["20-F"]


def test_clean_html_drops_hidden_xbrl():
    out = fx.clean_html(HTML)
    assert "hidden xbrl junk" not in out and "Risk Factors" in out


def test_markdown_chunks_carry_their_item():
    text = fx.to_markdown(fx.clean_html(HTML))
    rows = fx.filing_rows("ACME", 1, {"form": "10-K", "accessionNumber": "a-3", "filingDate": "2026-02-01",
                                      "reportDate": "2025-12-31"}, text, "u", "r", None)
    assert len(rows) >= 3
    assert all(r["n_chars"] <= fx.CHUNK_SIZE for r in rows)
    by_section = {r["section"] for r in rows}
    assert any(s.startswith("Item 1A") for s in by_section)
    assert any(s.startswith("Item 7") for s in by_section)
    capex = [r for r in rows if "Capex rose" in r["chunk_text"] and "GPUs" not in r["chunk_text"]]
    assert capex and all(r["section"].startswith("Item 7") for r in capex)
    assert rows[0]["filing_date"] == date(2026, 2, 1) and [r["chunk_index"] for r in rows] == list(range(len(rows)))


def test_chunks_overlap():
    pieces = fx.chunk("word " * 2000, size=500, overlap=100)
    (s1, c1), (s2, c2) = pieces[0], pieces[1]
    assert s2 < s1 + len(c1)          # the second chunk starts before the first one ends


class FakeSec:
    def __init__(self):
        self.calls = []

    def cik_map(self):
        return {"ACME": 1}

    def submissions(self, cik):
        return SUBS

    def get(self, url):
        self.calls.append(url)
        return type("R", (), {"content": HTML.encode()})()


def test_fetch_skips_unknown_ticker_and_builds_rows():
    sec, kept = FakeSec(), []
    df, accs = fx.fetch(["ACME", "NOPE"], "run1", sec=sec, keep_raw=lambda p, b: kept.append(p))
    assert accs == ["a-3", "a-2"]
    assert set(df["ticker"]) == {"ACME"} and set(df["form"]) == {"10-K", "10-Q"}
    assert sec.calls[0] == "https://www.sec.gov/Archives/edgar/data/1/a3/k25.htm"
    assert kept == ["filings/raw/ACME/a-3.html", "filings/raw/ACME/a-2.html"]
    assert list(df.columns) == fx.COLS


def test_delete_is_scoped_to_accession_numbers(monkeypatch):
    seen = []

    class FakeBQ:
        def create_table(self, *a, **k):
            pass

        def query(self, sql, job_config=None):
            seen.append((sql, job_config))
            return type("J", (), {"result": lambda self: [[0]]})()

        def load_table_from_uri(self, *a, **k):
            return type("J", (), {"result": lambda self: None})()

    monkeypatch.setattr(fx.bigquery, "Client", lambda **k: FakeBQ())
    fx.to_bigquery("gs://b/x.parquet", ["a-3", "a-2", "a-3"])
    sql, cfg = seen[0]
    assert "accession_no IN UNNEST(@accs)" in sql
    assert cfg.query_parameters[0].values == ["a-2", "a-3"]


def test_tidy_removes_anchor_links_and_empty_cells():
    raw = "| | | |\n| --- | --- | --- |\n| [Item 1A.](#id1a) | | [Risk Factors](#id1a) |\nRevenue was $1,234 million."
    out = fx.tidy(raw)
    assert "#id1a" not in out and "---" not in out and "| |" not in out
    assert "Item 1A." in out and "Risk Factors" in out and "$1,234 million" in out


def test_item_heading_inside_table_cells():
    text = fx.tidy("intro text\n| Item 1A. | | | Risk Factors | | |\nWe could be hurt by demand.\n"
                   "| Item 7. | Management's Discussion and Analysis |\nRevenue grew.")
    marks = fx.sections(text)
    assert [m[1] for m in marks] == ["Cover", "Item 1A Risk Factors", "Item 7 Management's Discussion and Analysis"]
    assert fx.section_at(marks, text.index("Revenue")).startswith("Item 7")


def test_long_mdna_title_is_found():
    text = fx.tidy("x\n| ITEM 7. | | MANAGEMENT\u2019S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION AND RESULTS OF OPERATIONS | |\nCapex rose.")
    assert fx.section_at(fx.sections(text), text.index("Capex")).startswith("Item 7 MANAGEMENT")
