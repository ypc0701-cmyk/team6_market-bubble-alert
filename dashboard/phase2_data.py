"""Read-only Phase 2 data adapters. Live reads never use fixture fallbacks."""
import json
import re
from urllib.request import Request, urlopen

import pandas as pd

API_URL = "https://model-api-roeklc77pq-ue.a.run.app/basket"
SCORE_COLUMNS = ["ticker", "as_of", "prob_drop_20pct_60d", "rank_in_universe", "model_version", "trained_at", "model_name", "role", "universe_size", "pct_rank_in_universe", "prob_change_1w", "scored_at"]
EVAL_COLUMNS = ["model_name", "model_version", "split", "population", "metric", "value", "ci_low", "ci_high", "n_rows", "n_weeks", "beats_best_baseline", "evaluated_at"]
DIAL_COLUMNS = ["trade_date", "official_dial_level", "universe_dial_level", "universe_dial_label"]


def query_frame(project, dataset, table):
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,61}[a-z0-9]", project) or dataset not in {"marts", "marts_dev"}:
        raise ValueError("Invalid warehouse settings")
    if table not in {"model_scores", "model_evaluation", "universe_dial_daily", "basket_members"}:
        raise ValueError("Unsupported table")
    from google.cloud import bigquery
    clauses = {
        "model_scores": "WHERE as_of >= DATE_SUB(CURRENT_DATE(), INTERVAL 104 WEEK)",
        "model_evaluation": "WHERE split = 'test' AND population = 'universe'",
        "universe_dial_daily": "WHERE trade_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 105 WEEK)",
        "basket_members": "WHERE basket = 'speculative'",
    }
    client = bigquery.Client(project=project)
    try:
        job = client.query(f"SELECT * FROM `{project}.{dataset}.{table}` {clauses[table]}", location="US",
                           job_config=bigquery.QueryJobConfig(maximum_bytes_billed=1_000_000_000))
        rows = list(job.result(timeout=30))
        return pd.DataFrame([dict(row.items()) for row in rows])
    finally:
        client.close()


def fetch_basket():
    request = Request(API_URL, headers={"Accept": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def load_live(project, dataset="marts", query=None, fetch=None):
    query = query or query_frame
    fetch = fetch or fetch_basket
    data, notes = {}, []
    columns = {"model_scores": SCORE_COLUMNS, "model_evaluation": EVAL_COLUMNS,
               "universe_dial_daily": DIAL_COLUMNS,
               "basket_members": ["ticker", "added_date", "removed_date"]}
    for table, required in columns.items():
        try:
            frame = query(project, dataset, table)
            if frame.empty:
                frame = pd.DataFrame(columns=required)
                notes.append(f"{dataset}.{table}: no rows available.")
            elif not set(required).issubset(frame.columns):
                raise ValueError("Required contract columns are missing")
            for col in ("as_of", "trade_date", "added_date", "removed_date", "listing_date"):
                if col in frame:
                    frame[col] = pd.to_datetime(frame[col], errors="raise").dt.strftime("%Y-%m-%d")
            data[table] = frame
        except Exception as exc:
            notes.append(f"{dataset}.{table} unavailable ({type(exc).__name__}). Check the table, permissions and contract.")
            data[table] = pd.DataFrame(columns=required)
    scores = data["model_scores"]
    source = f"BigQuery {project}.{dataset}"
    # API currently serves the latest basket only; keep universe/history in BQ.
    if not scores.empty and dataset == "marts":
        try:
            payload = fetch()
            if payload.get("data_source") != "bigquery":
                raise ValueError("API is still serving dummy data")
            api = pd.DataFrame(payload.get("stocks", []))
            if api.empty or not set(SCORE_COLUMNS).issubset(api.columns):
                raise ValueError("API basket is empty or incomplete")
            week = scores.as_of.max()
            reference = scores.loc[scores.as_of.eq(week) & scores.role.eq("our_basket")]
            if api.ticker.duplicated().any() or set(api.ticker) != set(reference.ticker):
                raise ValueError("API basket coverage differs from warehouse")
            if not api.role.eq("our_basket").all() or not api.as_of.eq(week).all():
                raise ValueError("API date or population differs from warehouse")
            left = api.set_index("ticker").sort_index()
            right = reference.set_index("ticker").sort_index()
            for col in ("model_version", "model_name", "trained_at", "scored_at"):
                a, b = left[col], right[col]
                if col.endswith("_at"):
                    a, b = pd.to_datetime(a, utc=True), pd.to_datetime(b, utc=True)
                if not a.eq(b).all():
                    raise ValueError("API model/run differs from warehouse")
            p = pd.to_numeric(api.prob_drop_20pct_60d, errors="raise")
            if not p.between(0, 1).all():
                raise ValueError("Invalid API probabilities")
            keep = ~(scores.as_of.eq(week) & scores.role.eq("our_basket"))
            data["model_scores"] = pd.concat([scores.loc[keep], api[SCORE_COLUMNS]], ignore_index=True)
            source = "API latest basket + BigQuery universe/history/evaluation/dial"
        except Exception as exc:
            notes.append(f"API not used; retained BigQuery scores ({type(exc).__name__}: {exc}).")
    return data, notes, source


def expected_members(data, week):
    roster = data["basket_members"]
    active = roster.added_date.le(week) & (roster.removed_date.isna() | roster.removed_date.gt(week))
    if "listing_date" in roster:
        active &= roster.listing_date.le(week)
    return sorted(roster.loc[active, "ticker"].unique())
