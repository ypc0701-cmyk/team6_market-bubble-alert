"""Build Phase 2 predictions using current BigQuery model metadata."""

import argparse
import subprocess

from validate_phase2_training import (
    ROOT,
    DBT_BIN,
    DBT_PROJECT_DIR,
    DBT_PROFILES_DIR,
    DBT_TARGET,
)

from google.cloud import bigquery

PROJECT = "market-bubble-alert"
DATASET = "marts_dev"

MODELS = (
    "baseline_drawdown",
    "baseline_vol",
    "logistic",
    "boosted_trees",
)




def get_model_timestamps():
    client = bigquery.Client(project=PROJECT)
    timestamps = {}

    for name in MODELS:
        model_id = f"{PROJECT}.{DATASET}.phase2_{name}_dev"
        raw = client.get_model(model_id).to_api_repr()

        timestamps[name] = int(raw["creationTime"])

    return timestamps


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--enable-prod",
        action="store_true",
        help="Explicitly permit writing Phase 2 predictions to production",
    )
    args = parser.parse_args()

    if DBT_TARGET not in ("dev", "prod"):
        raise RuntimeError(f"Unsupported dbt target: {DBT_TARGET}")

    if DBT_TARGET == "prod" and not args.enable_prod:
        raise RuntimeError(
            "Production predictions require --enable-prod."
        )

    timestamps = get_model_timestamps()

    yaml_lines = [
        "phase2_enable_prod_scoring: "
        + ("true" if DBT_TARGET == "prod" else "false"),
        f"phase2_model_dataset: {DATASET}",
        "phase2_model_timestamps:",
    ]

    for name in MODELS:
        yaml_lines.append(f"  {name}: {timestamps[name]}")

    dbt_vars = "\n".join(yaml_lines)

    command = [
        str(DBT_BIN),
        "build",
        "--select",
        "model_predictions",
        "--project-dir",
        str(DBT_PROJECT_DIR),
        "--profiles-dir",
        str(DBT_PROFILES_DIR),
        "--target",
        DBT_TARGET,
        "--vars",
        dbt_vars,
    ]

    print("Using live BigQuery model timestamps:", timestamps, flush=True)

    subprocess.run(command, check=True, cwd=ROOT)

    print("Phase 2 predictions build completed successfully.")


if __name__ == "__main__":
    main()
