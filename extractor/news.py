"""Lane 1 news extractor (Phase 3): Finnhub company-news -> GCS landing zone -> BigQuery raw.news_items.

Tickers: the in-force speculative and megacap members of marts.basket_members (11 + 7 = 18).
Free tier: 1 year of history, 60 calls per minute. Needs env var FINNHUB_API_KEY.

One row per (ticker, news_id). The same article can appear under several tickers; each copy is
kept, because downstream work (tagging, the weekly brief) is per ticker.

Reruns are safe: the load deletes only the (published_date range, ticker) slice it is about to
write, then appends. Same pattern as raw.prices_raw.
"""
import argparse
import hashlib
import io
import os
import time
import uuid
from datetime import date, timedelta

import pandas as pd
import requests
from google.cloud import bigquery, storage

PROJECT = "market-bubble-alert"
BUCKET = "market-bubble-alert-landing"
TABLE = f"{PROJECT}.raw.news_items"
MEMBERS_DATASET = "marts"
URL = "https://finnhub.io/api/v1/company-news"
TZ = "America/New_York"   # published_date is the US market date, like trade_date
WINDOW_DAYS = 7           # one call covers a week
SPLIT_AT = 200            # a window this full may be capped by Finnhub; split it and ask again
PAUSE = 1.1               # seconds between calls, keeps us under 60 per minute

# Fallback if basket_members can't be read, so the daily run still gets news.
TICKERS = [
    "CRWV", "NBIS", "IREN", "APLD", "WULF", "CIFR", "SMCI", "AI", "SOUN", "BBAI", "SPCX",
    "MSFT", "GOOGL", "META", "AMZN", "NVDA", "AVGO", "ORCL",
]

COLS = ["published_date", "ticker", "news_id", "published_at", "headline", "summary",
        "source", "url", "category", "related", "ingested_at", "run_id"]
SCHEMA = [
    bigquery.SchemaField("published_date", "DATE"),
    bigquery.SchemaField("ticker", "STRING"),
    bigquery.SchemaField("news_id", "INT64"),
    bigquery.SchemaField("published_at", "TIMESTAMP"),
    bigquery.SchemaField("headline", "STRING"),
    bigquery.SchemaField("summary", "STRING"),
    bigquery.SchemaField("source", "STRING"),
    bigquery.SchemaField("url", "STRING"),
    bigquery.SchemaField("category", "STRING"),
    bigquery.SchemaField("related", "STRING"),
    bigquery.SchemaField("ingested_at", "TIMESTAMP"),
    bigquery.SchemaField("run_id", "STRING"),
]

MEMBERS_SQL = """
SELECT DISTINCT UPPER(ticker) AS ticker
FROM `{table}`
WHERE basket IN ('speculative', 'megacap')
  AND SAFE_CAST(CAST(added_date AS STRING) AS DATE) <= @end
  AND (SAFE_CAST(NULLIF(CAST(removed_date AS STRING), '') AS DATE) IS NULL
       OR SAFE_CAST(CAST(removed_date AS STRING) AS DATE) > @start)
"""


def load_tickers(start, end, credentials=None, dataset=MEMBERS_DATASET):
    """Speculative + megacap names in force during [start, end]."""
    bq = bigquery.Client(project=PROJECT, credentials=credentials)
    try:
        job = bq.query(MEMBERS_SQL.format(table=f"{PROJECT}.{dataset}.basket_members"),
                       job_config=bigquery.QueryJobConfig(query_parameters=[
                           bigquery.ScalarQueryParameter("start", "DATE", start),
                           bigquery.ScalarQueryParameter("end", "DATE", end)]))
        tickers = sorted(r.ticker for r in job.result())
    except Exception as e:
        print(f"WARN could not read {dataset}.basket_members ({e}); using the fixed list")
        tickers = []
    tickers = tickers or list(TICKERS)
    print(f"News tickers: {len(tickers)}")
    return tickers


def windows(start, end, days=WINDOW_DAYS):
    """[start, end] cut into back-to-back windows of `days` days (last one may be shorter)."""
    out, s = [], start
    while s <= end:
        e = min(s + timedelta(days=days - 1), end)
        out.append((s, e))
        s = e + timedelta(days=1)
    return out


def call(session, ticker, start, end, key, tries=4):
    """One Finnhub request. Waits and retries on 429 or a server error."""
    for i in range(tries):
        time.sleep(PAUSE)
        r = session.get(URL, params={"symbol": ticker, "from": str(start), "to": str(end),
                                     "token": key}, timeout=30)
        if r.status_code == 200:
            data = r.json()
            return data if isinstance(data, list) else []
        if r.status_code == 429 or r.status_code >= 500:
            wait = 60 if r.status_code == 429 else 5 * (i + 1)
            print(f"WARN Finnhub {r.status_code} for {ticker} {start}..{end}; retry in {wait}s")
            time.sleep(wait)
            continue
        raise RuntimeError(f"Finnhub {r.status_code} for {ticker}: {r.text[:200]}")
    raise RuntimeError(f"Finnhub kept failing for {ticker} {start}..{end}")


def fetch_window(session, ticker, start, end, key):
    """Items for one window. If the window looks capped, split it in half and fetch each half."""
    items = call(session, ticker, start, end, key)
    if len(items) >= SPLIT_AT and start < end:
        mid = start + (end - start) // 2
        return (fetch_window(session, ticker, start, mid, key)
                + fetch_window(session, ticker, mid + timedelta(days=1), end, key))
    return items


def to_frame(items_by_ticker, start, end, run_id):
    """Raw Finnhub items -> clean rows. Drops items with no id, time or headline, items whose
    market date falls outside [start, end], and duplicates of (ticker, news_id)."""
    rows = [{"ticker": t, **it} for t, items in items_by_ticker.items() for it in items]
    df = pd.DataFrame(rows, columns=["ticker", "id", "datetime", "headline", "summary",
                                     "source", "url", "category", "related"])
    df = df.rename(columns={"id": "news_id"})
    df["news_id"] = pd.to_numeric(df["news_id"], errors="coerce")
    df["datetime"] = pd.to_numeric(df["datetime"], errors="coerce")
    df["headline"] = df["headline"].fillna("").astype(str).str.strip()
    df = df[df["news_id"].notna() & (df["datetime"] > 0) & (df["headline"] != "")].copy()
    df["news_id"] = df["news_id"].astype("int64")
    df["published_at"] = pd.to_datetime(df["datetime"], unit="s", utc=True)
    df["published_date"] = df["published_at"].dt.tz_convert(TZ).dt.date
    df = df[(df["published_date"] >= start) & (df["published_date"] <= end)]
    df = df.drop_duplicates(subset=["ticker", "news_id"]).reset_index(drop=True)
    for c in ["summary", "source", "url", "category", "related"]:
        df[c] = df[c].astype("string")
    df["ingested_at"] = pd.Timestamp.now(tz="UTC").floor("s")
    df["run_id"] = pd.Series([run_id] * len(df), dtype="string", index=df.index)
    return df[COLS]


def fetch(start, end, run_id, tickers=None, key=None):
    key = key or os.environ.get("FINNHUB_API_KEY")
    if not key:
        raise SystemExit("FINNHUB_API_KEY is not set")
    tickers = list(tickers) if tickers else list(TICKERS)
    got, failed = {}, []
    with requests.Session() as s:
        for t in tickers:
            try:
                got[t] = [it for a, b in windows(start, end) for it in fetch_window(s, t, a, b, key)]
            except Exception as e:
                print(f"ERROR {t}: {e}")
                failed.append(t)
    if failed:
        print(f"ERROR no news for {len(failed)} tickers: {', '.join(failed)}")
    if len(failed) == len(tickers):
        raise SystemExit("Finnhub failed for every ticker")
    df = to_frame(got, start, end, run_id)
    print("Articles per ticker:", df.groupby("ticker").size().to_dict())
    # Only tickers that were fetched get their old rows replaced; failed ones keep theirs.
    return df, [t for t in tickers if t not in failed]


def file_name(tickers, start, end):
    key = ",".join(sorted(set(tickers))) + f"|{start}|{end}"
    return "news_" + hashlib.sha1(key.encode()).hexdigest()[:10]


def to_gcs(df, tickers, start, end, credentials=None, prefix="news"):
    """One parquet for the whole run, filed under the run's end date. Same inputs overwrite it."""
    bucket = storage.Client(project=PROJECT, credentials=credentials).bucket(BUCKET)
    path = f"{prefix}/end_date={end}/{file_name(tickers, start, end)}.parquet"
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, coerce_timestamps="us")
    bucket.blob(path).upload_from_string(buf.getvalue())
    return f"gs://{BUCKET}/{path}"


def to_bigquery(uri, start, end, tickers, credentials=None, table_id=TABLE):
    """Replace the (date range, ticker) slice in one transaction, so a failed load never leaves
    the slice half-deleted. Reruns never duplicate, and a run for a few tickers never touches the
    others.

    1. Load the parquet into a short-lived staging table (expires in 1 day as a safety net).
    2. In one BigQuery transaction: delete the slice from the target, insert the staging rows.
       If anything fails, BigQuery rolls the whole transaction back.
    3. Drop the staging table.
    """
    bq = bigquery.Client(project=PROJECT, credentials=credentials)
    table = bigquery.Table(table_id, schema=SCHEMA)
    table.time_partitioning = bigquery.TimePartitioning(field="published_date")
    table.clustering_fields = ["ticker"]
    bq.create_table(table, exists_ok=True)

    stage_id = f"{table_id}__stage_{uuid.uuid4().hex[:10]}"
    stage = bigquery.Table(stage_id, schema=SCHEMA)
    stage.expires = pd.Timestamp.now(tz="UTC").to_pydatetime() + timedelta(days=1)
    bq.create_table(stage)
    try:
        bq.load_table_from_uri(uri, stage_id, job_config=bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.PARQUET,
            write_disposition="WRITE_TRUNCATE", schema=SCHEMA)).result()
        cols = ", ".join(COLS)
        bq.query(
            f"""BEGIN TRANSACTION;
DELETE FROM `{table_id}` WHERE published_date BETWEEN @start AND @end AND ticker IN UNNEST(@tickers);
INSERT INTO `{table_id}` ({cols}) SELECT {cols} FROM `{stage_id}`;
COMMIT TRANSACTION;""",
            job_config=bigquery.QueryJobConfig(query_parameters=[
                bigquery.ScalarQueryParameter("start", "DATE", start),
                bigquery.ScalarQueryParameter("end", "DATE", end),
                bigquery.ArrayQueryParameter("tickers", "STRING", sorted(set(tickers)))]),
        ).result()
    finally:
        bq.delete_table(stage_id, not_found_ok=True)
    n = list(bq.query(f"SELECT COUNT(*) FROM `{table_id}`").result())[0][0]
    print(f"{table_id} now has {n} rows")


def load(df, tickers, start, end, credentials=None, table_id=TABLE, prefix="news"):
    if df.empty:
        print("No articles to load; table left as is")
        return
    uri = to_gcs(df, tickers, start, end, credentials=credentials, prefix=prefix)
    to_bigquery(uri, start, end, tickers, credentials=credentials, table_id=table_id)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--start", type=date.fromisoformat, default=date.today() - timedelta(days=7))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--run-id", default=None)
    p.add_argument("--tickers", default=None, help="Comma-separated, e.g. NVDA,CRWV")
    p.add_argument("--members-dataset", default=MEMBERS_DATASET)
    p.add_argument("--table", default=TABLE, help="Target table (default: raw.news_items)")
    p.add_argument("--gcs-prefix", default="news")
    p.add_argument("--dry-run", action="store_true", help="Fetch only; write nothing")
    a = p.parse_args()
    if a.tickers:
        tickers = [t.strip().upper() for t in a.tickers.split(",") if t.strip()]
    else:
        tickers = load_tickers(a.start, a.end, dataset=a.members_dataset)
    df, ok = fetch(a.start, a.end, a.run_id, tickers=tickers)
    print(f"Fetched {len(df)} articles, {df['ticker'].nunique()} tickers, "
          f"{df['published_date'].nunique()} dates")
    if a.dry_run:
        print(df[["published_date", "ticker", "source", "headline"]].head(5).to_string())
    else:
        load(df, ok, a.start, a.end, table_id=a.table, prefix=a.gcs_prefix)
