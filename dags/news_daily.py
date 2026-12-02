"""Lane 1 news pipeline (Phase 3): Finnhub company-news -> GCS -> BigQuery raw.news_items.

Tickers: in-force speculative + megacap names in marts.basket_members (18).
Runs weekdays at 22:20 UTC, inside the deployment's wake window and after prices_daily starts.
Each run re-pulls the last 7 days, so weekend news and late articles land; reruns are idempotent.
Kept apart from prices_daily on purpose: a news failure never blocks prices or the dial.

Needs on the deployment: Airflow connection google_cloud_default, secret env vars
FINNHUB_API_KEY and SLACK_WEBHOOK_URL.
"""
from datetime import datetime, timedelta

import pendulum
from airflow.sdk import dag, get_current_context, task


def notify_slack_on_failure(context):
    """Posts to Slack when a task fails for good (after retries)."""
    import os

    import requests

    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        print("SLACK_WEBHOOK_URL not set; skipping Slack alert")
        return
    ti = context["ti"]
    text = (f":red_circle: *{ti.dag_id}* failed\n"
            f"Task: `{ti.task_id}` | Run: `{context.get('run_id')}`\n"
            f"Error: {context.get('exception')}\n"
            f"Log: {getattr(ti, 'log_url', 'see Airflow UI')}")
    requests.post(url, json={"text": text}, timeout=10)


@dag(
    dag_id="news_daily",
    schedule="20 22 * * 1-5",
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"owner": "lane1", "retries": 2, "retry_delay": timedelta(minutes=5),
                  "on_failure_callback": notify_slack_on_failure},
    tags=["lane1", "ingestion", "phase3"],
)
def news_daily():

    @task
    def extract_and_load_news():
        import json

        from airflow.sdk import Connection
        from google.oauth2 import service_account

        from extractor.news import fetch, load, load_tickers

        ctx = get_current_context()
        end = (ctx.get("data_interval_end") or pendulum.now("UTC")).date()
        start = end - timedelta(days=7)
        key = Connection.get("google_cloud_default").extra_dejson["keyfile_dict"]
        creds = service_account.Credentials.from_service_account_info(
            key if isinstance(key, dict) else json.loads(key))

        tickers = load_tickers(start, end, credentials=creds)
        df, ok = fetch(start, end, ctx["run_id"], tickers=tickers)
        load(df, ok, start, end, credentials=creds)
        return {"articles": len(df), "tickers_ok": len(ok), "tickers_asked": len(tickers)}

    extract_and_load_news()


news_daily()
