# Phase 3 (GenAI) platform: Gemini on Vertex AI and the ai_datasets dataset.
# Plan: Team 6 Phase 3 Plan (Dec 2), part 7.

resource "google_project_service" "vertex_ai" {
  service            = "aiplatform.googleapis.com"
  disable_on_destroy = false
}

# Headline tags (part 3) and filing embeddings (part 4) land here.
resource "google_bigquery_dataset" "ai_datasets" {
  dataset_id                 = "ai_datasets"
  location                   = var.location
  description                = "Phase 3 LLM outputs: news_tags, filing_embeddings"
  delete_contents_on_destroy = false
}

# The DAG calls Gemini and the embedding model (parts 3, 4, 5).
# A service account role, not an API key, so there is no key to leak.
# Writing to ai_datasets needs no new role: airflow-pipeline already has
# BigQuery Data Editor on the project.
resource "google_project_iam_member" "airflow_pipeline_vertex" {
  project    = var.project_id
  role       = "roles/aiplatform.user"
  member     = "serviceAccount:${google_service_account.airflow_pipeline.email}"
  depends_on = [google_project_service.vertex_ai]
}
