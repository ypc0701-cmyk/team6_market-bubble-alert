# Read access for the dashboard's News Sentiment page (PR #131).
# dashboard-runtime itself is managed by hand (see README IAM table); these
# table-level grants are additive and read-only. The page reads tagged
# headlines and joins the raw news rows for source links. No write access,
# no Vertex AI: the dashboard makes no Gemini calls.

locals {
  dashboard_runtime = "serviceAccount:dashboard-runtime@${var.project_id}.iam.gserviceaccount.com"
}

resource "google_bigquery_table_iam_member" "dashboard_news_tags" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.ai_datasets.dataset_id
  table_id   = "news_tags"
  role       = "roles/bigquery.dataViewer"
  member     = local.dashboard_runtime
}

resource "google_bigquery_table_iam_member" "dashboard_news_items" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.layer["raw"].dataset_id
  table_id   = "news_items"
  role       = "roles/bigquery.dataViewer"
  member     = local.dashboard_runtime
}
