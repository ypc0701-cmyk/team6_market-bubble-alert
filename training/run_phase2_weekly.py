"""Run the Lane 2 Phase 2 development workflow."""

import argparse
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

from airflow_credentials import airflow_credentials



ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def run_script(relative_path, *args):
    command = [PYTHON, str(ROOT / relative_path), *args]
    print(f"Running: {relative_path}", flush=True)
    subprocess.run(command, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--retrain",
        action="store_true",
        help="Replace all four development BigQuery ML models",
    )
    parser.add_argument(
        "--airflow",
        action="store_true",
        help="Use the existing Airflow Google Cloud connection",
    )
    parser.add_argument(
        "--prod-scoring",
        action="store_true",
        help="Explicitly publish evaluated Phase 2 predictions and scores to marts",
    )
    args = parser.parse_args()

    if args.prod_scoring and args.retrain:
        parser.error(
            "--prod-scoring cannot be combined with --retrain. "
            "Production retraining is not implemented."
        )

    # Select credentials before checking the active dbt target.
    context = (
        airflow_credentials(target="prod" if args.prod_scoring else "dev")
        if args.airflow
        else nullcontext()
    )

    with context:
        from validate_phase2_training import DBT_TARGET

        expected_target = "prod" if args.prod_scoring else "dev"
        if DBT_TARGET != expected_target:
            raise RuntimeError(
                f"Expected dbt target {expected_target}, got {DBT_TARGET}"
            )

        if args.prod_scoring:
            execute_production_scoring()
        else:
            execute_workflow(args)



def execute_production_scoring():
    """Publish evaluated scores using existing development-trained BQML models.

    This workflow never invokes training macros or replaces trained models.
    Production weekly retraining requires a separate reviewed implementation.
    """
    print(
        "PRODUCTION SCORING: reusing existing marts_dev models; "
        "NO RETRAINING",
        flush=True,
    )

    # Fail closed: never reuse an earlier production R6 decision.
    # A successful evaluation must generate both files again.
    production_output = ROOT / "evaluation" / "output_prod"
    for filename in ("serving_decision.json", "model_evaluation.csv"):
        stale_file = production_output / filename
        stale_file.unlink(missing_ok=True)

    print("Previous production serving artifacts cleared.", flush=True)

    run_script(
        "training/build_phase2_predictions.py",
        "--enable-prod",
    )

    run_script(
        "evaluation/evaluate_phase2.py",
        "--bq-project", "market-bubble-alert",
        "--bq-dataset", "marts",
        "--out", "evaluation/output_prod",
        "--write-bq",
    )

    run_script(
        "training/build_phase2_scores.py",
        "--enable-prod",
    )

    print(
        "PRODUCTION SCORING COMPLETED. "
        "MLflow development tracking is unchanged.",
        flush=True,
    )

def execute_workflow(args):
    # Always refresh training data and enforce R3.
    run_script("training/train_phase2.py", *(
        ["--execute"] if args.retrain else []
    ))

    # Predictions must reference current BigQuery model versions.
    run_script("training/build_phase2_predictions.py")

    # Run the registered R6/R7 evaluation and write dev results.
    run_script(
        "evaluation/evaluate_phase2.py",
        "--bq-project", "market-bubble-alert",
        "--bq-dataset", "marts_dev",
        "--write-bq",
    )

    # Select the evaluated model and refresh scores.
    run_script("training/build_phase2_scores.py")

    # Log current model versions and metrics to MLflow.
    run_script("training/track_phase2_models.py")

    print("LANE 2 DEVELOPMENT WORKFLOW COMPLETED.", flush=True)


if __name__ == "__main__":
    main()
