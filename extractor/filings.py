"""Lane 1 filings extractor (Phase 3 part 2): SEC EDGAR -> parse -> chunk -> GCS -> BigQuery raw.filing_chunks.

For each in-force speculative and megacap name (18) it takes the latest annual report (10-K, or
20-F / 40-F for foreign filers) and the latest 10-Q, as listed by the SEC submissions API.

Steps per filing:
  1. Download the primary HTML document from EDGAR (raw copy kept in GCS).
  2. Strip the hidden inline-XBRL header, then convert HTML to markdown with MarkItDown.
  3. Split into overlapping chunks (RecursiveCharacterTextSplitter, as in Session 12).
  4. Tag each chunk with the 10-K / 10-Q item it falls under (e.g. "Item 1A Risk Factors").

Loads are safe to rerun: the rows of each accession number being loaded are deleted first.
Needs env var SEC_USER_AGENT, e.g. "Team6 BA882 you@bu.edu" (the SEC requires a contact).
"""
import argparse
import io
import os
import re
import tempfile
import time
from datetime import date

import pandas as pd
import requests
from google.cloud import bigquery, storage

PROJECT = "market-bubble-alert"
BUCKET = "market-bubble-alert-landing"
TABLE = f"{PROJECT}.raw.filing_chunks"
MEMBERS_DATASET = "marts"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
ANNUAL_FORMS = ("10-K", "20-F", "40-F")
QUARTERLY_FORMS = ("10-Q",)
CHUNK_SIZE = 2000          # characters; filings are long, so bigger than the 350 used for transcripts
CHUNK_OVERLAP = 200
PAUSE = 0.15               # SEC allows 10 requests per second

TICKERS = [
    "CRWV", "NBIS", "IREN", "APLD", "WULF", "CIFR", "SMCI", "AI", "SOUN", "BBAI", "SPCX",
    "MSFT", "GOOGL", "META", "AMZN", "NVDA", "AVGO", "ORCL",
]

COLS = ["ticker", "cik", "form", "accession_no", "filing_date", "report_date", "section",
        "chunk_index", "chunk_text", "n_chars", "source_url", "ingested_at", "run_id"]
SCHEMA = [
    bigquery.SchemaField("ticker", "STRING"),
    bigquery.SchemaField("cik", "INT64"),
    bigquery.SchemaField("form", "STRING"),
    bigquery.SchemaField("accession_no", "STRING"),
    bigquery.SchemaField("filing_date", "DATE"),
    bigquery.SchemaField("report_date", "DATE"),
    bigquery.SchemaField("section", "STRING"),
    bigquery.SchemaField("chunk_index", "INT64"),
    bigquery.SchemaField("chunk_text", "STRING"),
    bigquery.SchemaField("n_chars", "INT64"),
    bigquery.SchemaField("source_url", "STRING"),
    bigquery.SchemaField("ingested_at", "TIMESTAMP"),
    bigquery.SchemaField("run_id", "STRING"),
]

MEMBERS_SQL = """
SELECT DISTINCT UPPER(ticker) AS ticker
FROM `{table}`
WHERE basket IN ('speculative', 'megacap')
  AND SAFE_CAST(CAST(added_date AS STRING) AS DATE) <= @end
  AND (SAFE_CAST(NULLIF(CAST(removed_date AS STRING), '') AS DATE) IS NULL
       OR SAFE_CAST(CAST(removed_date AS STRING) AS DATE) > @end)
"""

# A 10-K / 10-Q item heading on its own line, e.g. "Item 1A. Risk Factors", "ITEM 7 - MD&A",
# or a table row like "| Item 1A. | | | Risk Factors | | |" (how some filers lay out headings).
ITEM_RE = re.compile(r"(?im)^[#*\s|]*item\s+(\d{1,2}[a-c]?)\b[\s.:\-–—*|]*([^\n|]{0,160}?)[\s|*]*$")


def load_tickers(credentials=None, dataset=MEMBERS_DATASET):
    bq = bigquery.Client(project=PROJECT, credentials=credentials)
    try:
        job = bq.query(MEMBERS_SQL.format(table=f"{PROJECT}.{dataset}.basket_members"),
                       job_config=bigquery.QueryJobConfig(query_parameters=[
                           bigquery.ScalarQueryParameter("end", "DATE", date.today())]))
        tickers = sorted(r.ticker for r in job.result())
    except Exception as e:
        print(f"WARN could not read {dataset}.basket_members ({e}); using the fixed list")
        tickers = []
    return tickers or list(TICKERS)


class Sec:
    """Small EDGAR client: one session, the required User-Agent, a pause between calls."""

    def __init__(self, user_agent=None, session=None):
        ua = user_agent or os.environ.get("SEC_USER_AGENT")
        if not ua:
            raise SystemExit("SEC_USER_AGENT is not set, e.g. 'Team6 BA882 you@bu.edu'")
        self.s = session or requests.Session()
        self.s.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})

    def get(self, url, tries=3):
        for i in range(tries):
            time.sleep(PAUSE)
            r = self.s.get(url, timeout=60)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 503) or r.status_code >= 500:
                time.sleep(5 * (i + 1))
                continue
            raise RuntimeError(f"SEC {r.status_code} for {url}")
        raise RuntimeError(f"SEC kept failing for {url}")

    def cik_map(self):
        data = self.get(TICKERS_URL).json()
        return {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}

    def submissions(self, cik):
        return self.get(SUBMISSIONS_URL.format(cik=cik)).json()


def latest_filings(submissions, annual=ANNUAL_FORMS, quarterly=QUARTERLY_FORMS):
    """From a submissions JSON, the newest filing of each kind: [annual, quarterly] (either may be missing)."""
    rec = submissions.get("filings", {}).get("recent", {})
    rows = [dict(zip(rec.keys(), vals)) for vals in zip(*rec.values())] if rec else []
    out = []
    for forms in (annual, quarterly):
        hits = [r for r in rows if r.get("form") in forms and r.get("primaryDocument")]
        if hits:
            out.append(max(hits, key=lambda r: r.get("filingDate", "")))
    return out


def clean_html(html):
    """Drop the hidden inline-XBRL header and display:none blocks, which are machine tags, not text."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["ix:header", "script", "style"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"display\s*:\s*none", re.I)):
        tag.decompose()
    return str(soup)


def to_markdown(html):
    """HTML -> markdown with MarkItDown (one of the parsers from the Session 12 links)."""
    from markitdown import MarkItDown

    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(html)
        path = f.name
    try:
        text = MarkItDown().convert(path).text_content
    finally:
        os.unlink(path)
    return tidy(text)


def tidy(text):
    """Remove markdown noise that carries no meaning for search: in-page links, empty table cells,
    divider rows. Keeps the words and the numbers."""
    text = re.sub(r"\[([^\]]*)\]\(#[^)]*\)", r"\1", text)          # [Item 1A.](#id123) -> Item 1A.
    text = re.sub(r"(?m)^(?=[^\n]*\|)[\s|:\-]+$\n?", "", text)      # rows of only | - : (table dividers)
    text = re.sub(r"\|(?:\s*\|)+", "|", text)                        # | | | -> |
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def sections(text):
    """(start offset, label) for each item heading, in order. Text before the first heading is 'Cover'."""
    out = [(0, "Cover")]
    for m in ITEM_RE.finditer(text):
        title = re.sub(r"[*_#|]+", "", m.group(2)).strip(" .:-")
        out.append((m.start(), f"Item {m.group(1).upper()}" + (f" {title}" if title else "")))
    return out


def section_at(marks, pos):
    label = marks[0][1]
    for start, name in marks:
        if start > pos:
            break
        label = name
    return label


def chunk(text, size=CHUNK_SIZE, overlap=CHUNK_OVERLAP):
    """[(start offset, chunk text)] with RecursiveCharacterTextSplitter."""
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    sp = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=overlap,
                                        add_start_index=True)
    return [(d.metadata["start_index"], d.page_content) for d in sp.create_documents([text])]


def filing_rows(ticker, cik, f, text, url, run_id, now):
    marks = sections(text)
    rows = []
    for i, (start, piece) in enumerate(chunk(text)):
        rows.append({
            "ticker": ticker, "cik": cik, "form": f["form"],
            "accession_no": f["accessionNumber"],
            "filing_date": date.fromisoformat(f["filingDate"]),
            "report_date": date.fromisoformat(f["reportDate"]) if f.get("reportDate") else None,
            "section": section_at(marks, start), "chunk_index": i, "chunk_text": piece,
            "n_chars": len(piece), "source_url": url, "ingested_at": now, "run_id": run_id,
        })
    return rows


def fetch(tickers, run_id, sec=None, keep_raw=None):
    """Returns (DataFrame of chunks, list of accession numbers loaded). keep_raw(path, bytes) stores raw HTML."""
    sec = sec or Sec()
    ciks = sec.cik_map()
    now = pd.Timestamp.now(tz="UTC").floor("s")
    rows, accs = [], []
    for t in tickers:
        cik = ciks.get(t)
        if not cik:
            print(f"WARN no SEC CIK for {t}; skipped")
            continue
        try:
            found = latest_filings(sec.submissions(cik))
        except Exception as e:
            print(f"ERROR {t}: submissions failed ({e})")
            continue
        if not found:
            print(f"WARN {t}: no 10-K/20-F/40-F/10-Q found")
        for f in found:
            acc = f["accessionNumber"]
            url = ARCHIVE_URL.format(cik=cik, acc=acc.replace("-", ""), doc=f["primaryDocument"])
            try:
                raw = sec.get(url).content
                if keep_raw:
                    keep_raw(f"filings/raw/{t}/{acc}.html", raw)
                text = to_markdown(clean_html(raw.decode("utf-8", errors="replace")))
            except Exception as e:
                print(f"ERROR {t} {f['form']} {acc}: {e}")
                continue
            new = filing_rows(t, cik, f, text, url, run_id, now)
            print(f"{t:6} {f['form']:5} {f['filingDate']}  {len(text):>8,} chars -> {len(new):>4} chunks")
            rows += new
            accs.append(acc)
    df = pd.DataFrame(rows, columns=COLS)
    df["run_id"] = df["run_id"].astype("string")
    return df, accs


def gcs_writer(credentials=None):
    bucket = storage.Client(project=PROJECT, credentials=credentials).bucket(BUCKET)
    return lambda path, data: bucket.blob(path).upload_from_string(data, content_type="text/html")


def to_gcs(df, credentials=None, prefix="filings/chunks"):
    bucket = storage.Client(project=PROJECT, credentials=credentials).bucket(BUCKET)
    path = f"{prefix}/load_date={date.today()}/chunks_{pd.Timestamp.now(tz='UTC'):%H%M%S}.parquet"
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, coerce_timestamps="us")
    bucket.blob(path).upload_from_string(buf.getvalue())
    return f"gs://{BUCKET}/{path}"


def to_bigquery(uri, accession_nos, credentials=None, table_id=TABLE):
    """Delete the rows of these filings, then append, so a rerun never duplicates."""
    bq = bigquery.Client(project=PROJECT, credentials=credentials)
    table = bigquery.Table(table_id, schema=SCHEMA)
    table.clustering_fields = ["ticker", "form"]
    bq.create_table(table, exists_ok=True)
    bq.query(f"DELETE FROM `{table_id}` WHERE accession_no IN UNNEST(@accs)",
             job_config=bigquery.QueryJobConfig(query_parameters=[
                 bigquery.ArrayQueryParameter("accs", "STRING", sorted(set(accession_nos)))])).result()
    bq.load_table_from_uri(uri, table_id, job_config=bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.PARQUET, write_disposition="WRITE_APPEND",
        schema=SCHEMA)).result()
    n = list(bq.query(f"SELECT COUNT(*) FROM `{table_id}`").result())[0][0]
    print(f"{table_id} now has {n} rows")


def load(df, accession_nos, credentials=None, table_id=TABLE, prefix="filings/chunks"):
    if df.empty:
        print("No chunks to load; table left as is")
        return
    to_bigquery(to_gcs(df, credentials, prefix), accession_nos, credentials, table_id)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--tickers", default=None, help="Comma-separated, e.g. NVDA,CRWV")
    p.add_argument("--run-id", default=None)
    p.add_argument("--table", default=TABLE, help="Target table (default: raw.filing_chunks)")
    p.add_argument("--gcs-prefix", default="filings/chunks")
    p.add_argument("--dry-run", action="store_true", help="Fetch and chunk only; write nothing")
    a = p.parse_args()
    tickers = ([t.strip().upper() for t in a.tickers.split(",") if t.strip()]
               if a.tickers else load_tickers())
    df, accs = fetch(tickers, a.run_id, keep_raw=None if a.dry_run else gcs_writer())
    print(f"Chunks: {len(df)} from {len(accs)} filings, {df['ticker'].nunique()} tickers")
    if a.dry_run:
        if not df.empty:
            print(df.groupby(["ticker", "form"])["section"].agg(lambda s: s.value_counts().head(3).to_dict()))
            print(df.iloc[len(df) // 3][["ticker", "form", "section", "chunk_text"]].to_dict())
    else:
        load(df, accs, table_id=a.table, prefix=a.gcs_prefix)
