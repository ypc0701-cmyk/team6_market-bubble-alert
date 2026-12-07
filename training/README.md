# Lane 2 — Phase 2 Training and Airflow Handoff

## Status

The development workflow has been executed successfully against
market-bubble-alert.marts_dev.

The Airflow DAG and service-account authentication adapter have passed
local syntax and mock tests. They have NOT been validated inside the
deployed Astro runtime.

Production deployment is not enabled.

## Implemented components

- Weekly feature engineering and forward-looking labels
- R3 training base-rate validation
- Four BigQuery ML models:
  - baseline_drawdown
  - baseline_vol
  - logistic
  - boosted_trees
- Versioned model predictions
- Lane 3 R6/R7 evaluation
- Machine-readable serving decision
- Version-validated model scores
- MLflow experiment tracking

## Validated development results

- Training rows: 21,813
- Training label base rate: 23.22%
- Prediction rows: 170,928
- Scored ticker-weeks: 42,732
- Evaluation metric rows: 80
- MLflow model-version runs: 4
- Current R6 served model: baseline_vol

These counts describe the validated development run. They are not
guaranteed to remain constant after new data or model retraining.

## Local development execution

From the repository root, with the Python environment and dbt profile
configured:

    .\.venv\Scripts\python.exe training\run_phase2_weekly.py

To explicitly retrain all four development models:

    .\.venv\Scripts\python.exe training\run_phase2_weekly.py --retrain

Retraining replaces existing development BigQuery ML models.
Do not use --retrain unless replacement is intended.

The workflow runs training-data refresh and R3 validation, predictions,
evaluation, scoring, and MLflow tracking in sequence.

## Airflow integration

DAG: dags/lane2_phase2_weekly.py

DAG ID: lane2_phase2_weekly_dev

Proposed schedule: Sunday at 23:00 UTC

The DAG starts paused, allows one active run, and does not automatically
retrain models.

Airflow entrypoint:

    python training/run_phase2_weekly.py --airflow

The credentials adapter expects google_cloud_default to contain a
service-account JSON key in keyfile_dict.

It creates temporary credentials and a dbt profile, then configures:

- GOOGLE_APPLICATION_CREDENTIALS
- LANE2_DBT_BIN
- LANE2_DBT_PROJECT_DIR
- LANE2_DBT_PROFILES_DIR
- LANE2_DBT_TARGET=dev

The development dbt target resolves Phase 2 marts to marts_dev.

MLflow tracking uses a Google-signed ID token for the private
Cloud Run service.

## Dependencies

Airflow Python dependencies are listed in the root requirements.txt.
The lightweight MLflow client is mlflow-skinny==2.22.0.

dbt uses the separate virtual environment defined in Dockerfile.

training/requirements.txt documents the full local MLflow dependency
configuration.

## Outstanding deployment validation

Before unpausing the DAG:

1. Verify that the Astro image includes training/, evaluation/, and dbt/.
2. Confirm Airflow imports the DAG without errors.
3. Confirm the Airflow task can retrieve google_cloud_default.
4. Verify service-account authentication against the private MLflow URL.
5. Verify BigQuery and dbt development permissions.
6. Verify writable evaluation/output/ storage.
7. Execute a controlled development run and inspect all task logs.
8. Confirm model version consistency and MLflow tracking results.
9. Review ID-token expiration and refresh behavior.
10. Confirm scheduling, operational ownership, and failure alerts.

Local Python tests and dependency resolution have passed, but a live
Astro container build and Airflow execution have not been performed.

## Safety limitations

- Production training, prediction, scoring, and tracking are disabled.
- The development workflow must not be treated as production deployment.
- The Airflow service-account key must never be committed to Git.
- Generated evaluation outputs are ignored by Git.
- The new weekly DAG must remain paused until live validation succeeds.

## GitHub

Branch: lane2/phase2-features-labels

Draft PR: https://github.com/ypc0701-cmyk/team6_market-bubble-alert/pull/103

The approved modeling and evaluation rules are documented in
docs/decision_log.md and docs/schema_contract_v0.3.md.


## Phase 3: Gemini news tagging and SEC filing retrieval

### News tagging
Source: raw.news_items; destination: ai_datasets.news_tags. Model: Gemini 3.5 Flash-Lite.
Preview: python training/run_news_tagging.py --since 2026-12-01 --limit 5
Production requires --execute --allow-prod-write --max-gemini-requests N.
Verified: 5 production news-tag rows, including 1 Gemini-classified candidate.

### SEC filing embeddings
Source: raw.filing_chunks; destination: ai_datasets.filing_embeddings.
Model: gemini-embedding-001; RETRIEVAL_DOCUMENT; 768 dimensions.
Preview: python training/run_filing_embeddings.py --ticker NVDA --form 10-K --section risk --limit 5
Production requires --execute --allow-prod-write --max-embedding-requests N.
Verified: 23 vectors across NVDA, GOOGL, META and CRWV (11 Risk Factors, 11 MD&A, 1 cover).

### Semantic retrieval
Query model task: RETRIEVAL_QUERY; retrieval: BigQuery VECTOR_SEARCH with cosine distance.
Preview: python training/search_filing_embeddings.py --question 'What risks does NVIDIA disclose?' --ticker NVDA --top-k 5
Add --execute to authorize one paid query embedding.
Verified: 3 Risk Factors and 2 MD&A passages in the top five NVIDIA results.

### Tests and limitations
26 regression tests passed (10 SEC, 9 news-tagging, 7 Airflow authentication).
These are manually executed workflows, not verified scheduled Phase 3 DAGs.
SEC indexing covers 23 of 8438 raw chunks; news tagging is a bounded sample.
Retrieval returns cited passages; grounded answer generation is not implemented.
Vertex AI requests may incur costs; retain all request budgets and write guards.


### Phase 3 Airflow authentication and handoff

Both production runners support Google Application Default Credentials
for local execution. When an Airflow subprocess supplies
`LANE2_GCP_KEY_JSON`, the shared `phase3_credentials()` helper
temporarily configures `GOOGLE_APPLICATION_CREDENTIALS` before
initializing BigQuery or Vertex AI clients.

The temporary credential file is removed after execution. No
service-account credentials should be printed or committed.

Entry points:
- `python training/run_news_tagging.py`
- `python training/run_filing_embeddings.py`

Both require their documented execution flags and explicit paid-request
budgets for production writes.

Lane 1 owns Airflow scheduling and deployment. These Lane 2 runners
are integration-ready at the code level, but scheduled execution in
Astronomer has not been verified. Do not claim automated production
tagging or embedding coverage until deployment succeeds.

Regression verification:
`python -m unittest discover -s training -p "test_*.py" -v`

As of 2026-12-05, all 26 Lane 2 regression tests and 28 selected
production dbt tests passed. The production scoring DAG was not changed.
