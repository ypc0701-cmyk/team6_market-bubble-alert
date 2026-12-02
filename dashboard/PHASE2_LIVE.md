# Phase 2 data modes

The sidebar selects Dummy preview (default) or Live. Set PHASE2_DATA_MODE=live
for a deployed live-first page. GCP_PROJECT defaults to market-bubble-alert;
BQ_DATASET defaults to marts. marts_dev is an explicit development setting and
never an automatic fallback.

Live mode reads model_scores (last 104 weeks), model_evaluation (test/universe),
universe_dial_daily and speculative basket_members using ADC. Queries are
read-only, capped at 1 GB billed each, time-limited, and cached for 60 seconds.
Refresh Phase 2 data clears this page's caches.

The latest basket is read from the model API when it reports bigquery and its
coverage, date, model and run timestamps match the warehouse snapshot. Otherwise
warehouse scores remain visible with an API warning. Universe distribution and
history, evaluation and daily dials come from BigQuery. No fixture is substituted
for a missing live table. Missing evaluation/dial data do not hide available scores.
Missing membership leaves the coverage denominator unknown.

A score older than seven calendar days triggers a display warning. This is a
heuristic, not the scheduled freshness monitor. Historical model evaluation is
explicitly retrospective. Production deployment and real-data acceptance remain
separate tasks (#86 and #87).

From the repository root:

```bash
python -m pytest dashboard/tests -q
PHASE2_DATA_MODE=live BQ_DATASET=marts python -m streamlit run dashboard/pages/2_Phase_2_Risk.py --server.port=8080 --server.address=0.0.0.0 --server.corsAllowedOrigins="https://8080-${WEB_HOST}" --browser.gatherUsageStats=false
```

Do not trigger training or write warehouse tables from the dashboard. The runtime
requires BigQuery Job User and read access to the chosen marts dataset. No keys
are stored in the image. Existing Phase 1 app.py is not modified by this change.
