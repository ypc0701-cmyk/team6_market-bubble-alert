"""Guarded development-only BigQuery news-tag writer."""

from uuid import uuid4

from google.cloud import bigquery

from news_tagging_output import NEWS_TAG_SCHEMA
from news_tagging_store import build_merge_sql


PROJECT = "market-bubble-alert"
DATASET = "marts_dev"
TARGET = f"{PROJECT}.{DATASET}.news_tags_dev"
PRODUCTION_TARGET = f"{PROJECT}.ai_datasets.news_tags"

KEY_FIELDS = (
    "ticker",
    "news_id",
    "model_version",
    "prompt_version",
)


def validate_rows(rows):
    """Validate rows before any BigQuery operation."""
    if not rows:
        raise ValueError("Refusing to write an empty batch")

    expected_fields = {
        field.name for field in NEWS_TAG_SCHEMA
    }

    seen = set()

    for index, row in enumerate(rows):
        if set(row) != expected_fields:
            raise ValueError(
                f"Row {index} does not match output schema"
            )

        key = tuple(row[field] for field in KEY_FIELDS)

        if any(value is None or value == "" for value in key):
            raise ValueError(
                f"Row {index} has an incomplete classification key"
            )

        if key in seen:
            raise ValueError(
                f"Duplicate classification key in batch: {key}"
            )

        seen.add(key)

        if row["status"] not in {
            "tagged",
            "skipped_no_explicit_match",
            "error",
        }:
            raise ValueError(
                f"Row {index} has an invalid status"
            )

        if row["status"] == "tagged":
            if row["company_relevant"] is None:
                raise ValueError(
                    f"Row {index} lacks Gemini classification"
                )

        if row["status"] != "tagged":
            if row["company_relevant"] is not None:
                raise ValueError(
                    f"Row {index} has inconsistent status"
                )

    return len(rows)


def write_news_tags(
    rows,
    *,
    client,
    allow_dev_write=False,
    allow_prod_write=False,
    target_table=TARGET,
):
    """MERGE into an explicitly authorized, schema-checked table."""

    validate_rows(rows)

    if target_table == TARGET:
        if not allow_dev_write or allow_prod_write:
            raise PermissionError(
                "Development write requires only allow_dev_write=True"
            )
    elif target_table == PRODUCTION_TARGET:
        if not allow_prod_write or allow_dev_write:
            raise PermissionError(
                "Production write requires only allow_prod_write=True"
            )
    else:
        raise ValueError("Unapproved BigQuery target")

    if client.project != PROJECT:
        raise ValueError(
            "BigQuery client is using an unexpected project"
        )

    target = client.get_table(target_table)

    expected_schema = {
        field.name: (field.field_type, field.mode)
        for field in NEWS_TAG_SCHEMA
    }

    actual_schema = {
        field.name: (field.field_type, field.mode)
        for field in target.schema
    }

    if actual_schema != expected_schema:
        raise ValueError(
            "Development target schema does not match contract"
        )

    target_dataset = target_table.split(".")[1]
    staging = (
        f"{PROJECT}.{target_dataset}."
        f"news_tags_stage_{uuid4().hex}"
    )

    try:
        job_config = bigquery.LoadJobConfig(
            schema=NEWS_TAG_SCHEMA,
            write_disposition=bigquery.WriteDisposition.WRITE_EMPTY,
        )

        load_job = client.load_table_from_json(
            rows,
            staging,
            job_config=job_config,
            location="US",
        )

        load_job.result()

        merge_sql = build_merge_sql(
            staging,
            target_table=target_table,
        )

        merge_job = client.query(
            merge_sql,
            location="US",
        )

        merge_job.result()

        return {
            "source_rows": len(rows),
            "affected_rows": merge_job.num_dml_affected_rows,
            "target": target_table,
        }

    finally:
        client.delete_table(
            staging,
            not_found_ok=True,
        )
