"""Phase 3 weekly GenAI run: the AI brief, news tagging and filing embeddings.

Starts when the weekly scoring DAG finishes (Asset "weekly_scores_done", sent by
lane2_phase2_weekly_dev.run_weekly_pipeline), so it only runs on Fridays, after the week's scores exist.
The run date comes from that signal's extra["run_date"]. A manual run uses today's New York date,
or {"run_date": "YYYY-MM-DD"} in the trigger conf.

Three independent tasks, so one failing never blocks the others:
  weekly_brief   brief/weekly_brief.py --as-of <run_date>   (Lane 3; never saves a brief that fails its checks)
  tag_news       training/run_news_tagging.py, batches of 50 for the week's headlines (Lane 2)
  embed_filings  training/run_filing_embeddings.py, batches of 50 Risk Factors + MD&A chunks (Lane 2)

Paid Gemini calls are capped per run by batch budgets (deployment env vars, optional):
  PHASE3_TAG_MAX_BATCHES (default 10 = up to 500 headlines), PHASE3_EMBED_MAX_BATCHES (default 4 per section).
Whatever is left is picked up next week; both runners skip items already done.

Needs on the deployment: connection google_cloud_default (airflow-pipeline, with Vertex AI User from #121),
SLACK_WEBHOOK_URL. Starts paused; unpause after a green manual run.
"""
from datetime import datetime, timedelta

from airflow.sdk import Asset, dag, get_current_context, task

SCORES_DONE = Asset("weekly_scores_done")
ROOT = "/usr/local/airflow"
BATCH = 50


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


def _run_date():
    """ISO market date for this run (see module docstring)."""
    import pendulum

    from extractor.phase3_batches import run_date_from_events

    ctx = get_current_context()
    conf = getattr(ctx.get("dag_run"), "conf", None) or {}
    if conf.get("run_date"):
        return pendulum.parse(conf["run_date"]).date().isoformat()
    return run_date_from_events(ctx.get("triggering_asset_events"),
                                pendulum.now("America/New_York").date())


class _gcp_env:
    """Child-process env with google_cloud_default written to a temp keyfile (ADC). Removed on exit."""

    def __enter__(self):
        import json
        import os
        import tempfile

        from airflow.sdk import Connection

        key = Connection.get("google_cloud_default").extra_dejson["keyfile_dict"]
        if isinstance(key, str):
            key = json.loads(key)
        if not isinstance(key, dict) or key.get("type") != "service_account":
            raise ValueError("google_cloud_default must contain service-account credentials")

        self._tmp = tempfile.TemporaryDirectory(prefix="phase3_")
        keyfile = os.path.join(self._tmp.name, "key.json")
        with open(keyfile, "w", encoding="utf-8") as f:
            json.dump(key, f)
        os.chmod(keyfile, 0o600)

        env = os.environ.copy()
        env.pop("LANE2_GCP_KEY_JSON", None)  # runners then use plain ADC
        env["GOOGLE_APPLICATION_CREDENTIALS"] = keyfile
        env["GOOGLE_CLOUD_PROJECT"] = "market-bubble-alert"
        return env

    def __exit__(self, *exc):
        self._tmp.cleanup()
        return False


@dag(
    dag_id="phase3_weekly",
    schedule=[SCORES_DONE],
    start_date=datetime(2026, 12, 1),
    catchup=False,
    is_paused_upon_creation=True,
    max_active_runs=1,
    default_args={"owner": "lane1", "retries": 2, "retry_delay": timedelta(minutes=5),
                  "on_failure_callback": notify_slack_on_failure},
    tags=["lane1", "phase3", "genai"],
)
def phase3_weekly():

    @task(execution_timeout=timedelta(minutes=20))
    def weekly_brief():
        import subprocess
        import sys

        run_date = _run_date()
        print(f"Weekly brief as of {run_date}", flush=True)
        with _gcp_env() as env:
            subprocess.run([sys.executable, "brief/weekly_brief.py", "--as-of", run_date],
                           cwd=ROOT, env=env, check=True)
        return run_date

    @task(execution_timeout=timedelta(minutes=75))
    def tag_news():
        from datetime import date

        from extractor.phase3_batches import env_int, run_batches

        run_date = date.fromisoformat(_run_date())
        since = (run_date - timedelta(days=6)).isoformat()
        max_batches = env_int("PHASE3_TAG_MAX_BATCHES", 10)
        args = ["training/run_news_tagging.py", "--since", since, "--limit", str(BATCH),
                "--execute", "--allow-prod-write", "--max-gemini-requests", str(BATCH)]
        with _gcp_env() as env:
            calls, selected, finished = run_batches(args, batch_size=BATCH, max_batches=max_batches,
                                                    env=env, cwd=ROOT)
        print(f"tag_news since {since}: {calls} calls, {selected} headlines, "
              f"{'all done' if finished else 'budget used, rest next week'}")
        return {"since": since, "calls": calls, "selected": selected, "finished": finished}

    @task(execution_timeout=timedelta(minutes=75))
    def embed_filings():
        from extractor.phase3_batches import env_int, run_batches

        max_batches = env_int("PHASE3_EMBED_MAX_BATCHES", 4)
        out = {}
        with _gcp_env() as env:
            for section in ("risk", "mda"):
                args = ["training/run_filing_embeddings.py", "--section", section, "--limit", str(BATCH),
                        "--execute", "--allow-prod-write", "--max-embedding-requests", str(BATCH)]
                calls, selected, finished = run_batches(args, batch_size=BATCH, max_batches=max_batches,
                                                        env=env, cwd=ROOT)
                print(f"embed_filings {section}: {calls} calls, {selected} chunks, "
                      f"{'all done' if finished else 'budget used, rest next week'}")
                out[section] = {"calls": calls, "selected": selected, "finished": finished}
        return out

    weekly_brief()
    tag_news()
    embed_filings()


phase3_weekly()
