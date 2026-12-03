"""Lane 2 weekly production scoring using existing development-trained models.

Starts when prices_daily.dbt_build succeeds (Asset "prices_daily_done"), and only scores
on Fridays: on other weekdays the run is skipped. A manual trigger always runs.
So Friday scoring always uses Friday's close, even if prices retry past 22:30 UTC.
Starts paused; unpause after the first manual run is green in Astro.

This workflow publishes production predictions, evaluation, and scores.
It does not retrain models.
"""

from datetime import datetime, timedelta

from airflow.sdk import Asset, dag, get_current_context, task

# Same name as in prices_daily.py; Airflow matches Assets by name.
PRICES_DONE = Asset("prices_daily_done")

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
        """True on Fridays (UTC) or for a manual trigger; otherwise the rest of the run is skipped."""
        import pendulum

        run_type = get_current_context()["dag_run"].run_type
        if getattr(run_type, "value", run_type) == "manual":
            print("Manual trigger: running")
            return True
        now = pendulum.now("UTC")
        print(f"Triggered by prices_daily_done at {now.isoformat()} ({now.format('dddd')})")
        return now.isoweekday() == 5

    @task
    def run_weekly_pipeline():
        import os
        import subprocess
        import sys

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

        print("Running Lane 2 production scoring workflow", flush=True)

        subprocess.run(
            command,
            cwd=root,
            check=True,
        )

    friday_or_manual() >> run_weekly_pipeline()


lane2_phase2_weekly_dev()
