"""Lane 2 weekly production scoring using existing development-trained models.

Starts when prices_daily.dbt_build succeeds (Asset "prices_daily_done"), and only scores
when that prices run is for a Friday: on other weekdays the run is skipped. The date comes
from the signal itself (extra["run_date"]), not the clock, so a Friday run that finishes after
midnight UTC is still scored. A manual trigger always runs.
Starts paused; unpause after the first manual run is green in Astro.

This workflow publishes production predictions, evaluation, and scores.
It does not retrain models.
"""

from datetime import datetime, timedelta

from airflow.sdk import Asset, dag, get_current_context, task

# Same name as in prices_daily.py; Airflow matches Assets by name.
PRICES_DONE = Asset("prices_daily_done")
# Sent when scoring succeeds; starts dags/phase3_weekly.py (brief, tagging, embeddings).
SCORES_DONE = Asset("weekly_scores_done")


def run_date_from_events(events, fallback):
    """Market date (ISO string) of the prices run that sent the signal.

    Uses extra["run_date"] set by prices_daily.dbt_build; for older events without it, the
    event's timestamp date; with no events at all, `fallback` (a date). Latest date wins.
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


def notify_slack_on_failure(context):
    """Notify Slack when the Lane 2 DAG fails."""
    import os
    import requests

    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        print("SLACK_WEBHOOK_URL not set; skipping Slack alert")
        return

    ti = context["ti"]
    message = (
        f":red_circle: *{ti.dag_id}* failed\n"
        f"Task: `{ti.task_id}` | Run: `{context.get('run_id')}`\n"
        f"Error: {context.get('exception')}\n"
        f"Log: {getattr(ti, 'log_url', 'see Airflow UI')}"
    )

    requests.post(
        url,
        json={"text": message},
        timeout=10,
    )


@dag(
    dag_id="lane2_phase2_weekly_dev",
    schedule=[PRICES_DONE],
    start_date=datetime(2026, 11, 1),
    catchup=False,
    is_paused_upon_creation=True,
    max_active_runs=1,
    default_args={
        "owner": "lane2",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "on_failure_callback": notify_slack_on_failure,
    },
    tags=["lane2", "phase2", "production-scoring"],
)
def lane2_phase2_weekly_dev():

    @task.short_circuit
    def friday_or_manual():
        """True when the prices run that sent the signal is for a Friday, or for a manual trigger."""
        from datetime import date

        import pendulum

        ctx = get_current_context()
        run_type = ctx["dag_run"].run_type
        if getattr(run_type, "value", run_type) == "manual":
            print("Manual trigger: running")
            return True
        run_date = date.fromisoformat(
            run_date_from_events(ctx.get("triggering_asset_events"), pendulum.now("UTC").date()))
        print(f"Triggered by prices_daily_done for run_date {run_date} ({run_date:%A})")
        return run_date.isoweekday() == 5

    @task(outlets=[SCORES_DONE])
    def run_weekly_pipeline():
        import json
        import os
        import subprocess
        import sys

        from airflow.sdk import Connection

        root = "/usr/local/airflow"
        script = os.path.join(
            root,
            "training",
            "run_phase2_weekly.py",
        )

        command = [
            sys.executable,
            script,
            "--airflow",
            "--prod-scoring",
        ]

        # Read the connection inside the Airflow task, where the
        # Airflow 3 task-runner connection context is available.
        key = Connection.get(
            "google_cloud_default"
        ).extra_dejson["keyfile_dict"]

        if isinstance(key, str):
            key = json.loads(key)

        if not isinstance(key, dict) or key.get("type") != "service_account":
            raise ValueError(
                "google_cloud_default must contain service-account credentials"
            )

        # Pass credentials through the child environment, not CLI args.
        # Never print the environment or the credential contents.
        env = os.environ.copy()
        env["LANE2_GCP_KEY_JSON"] = json.dumps(key)

        print("Running Lane 2 production scoring workflow", flush=True)

        subprocess.run(
            command,
            cwd=root,
            check=True,
            env=env,
        )

        # Tell phase3_weekly which market date was scored.
        import pendulum

        ctx = get_current_context()
        run_date = run_date_from_events(
            ctx.get("triggering_asset_events"),
            pendulum.now("America/New_York").date(),
        )
        ctx["outlet_events"][SCORES_DONE].extra = {"run_date": run_date}

    friday_or_manual() >> run_weekly_pipeline()


lane2_phase2_weekly_dev()
