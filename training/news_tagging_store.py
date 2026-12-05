"""Idempotent BigQuery SQL for news tagging results."""

import re

from news_tagging_output import NEWS_TAG_SCHEMA


KEY_FIELDS = (
    "ticker",
    "news_id",
    "model_version",
    "prompt_version",
)

ALLOWED_PROJECT = "market-bubble-alert"
ALLOWED_DATASET = "marts_dev"
ALLOWED_TABLE = "news_tags_dev"


def build_merge_sql(
    staging_table: str,
    target_table: str = (
        "market-bubble-alert.marts_dev.news_tags_dev"
    ),
) -> str:
    """Build a deduplicating MERGE statement without executing it."""

    allowed_target = (
        f"{ALLOWED_PROJECT}.{ALLOWED_DATASET}.{ALLOWED_TABLE}"
    )

    if target_table != allowed_target:
        raise ValueError(
            "Target must be the approved development table"
        )

    parts = staging_table.split(".")

    if len(parts) != 3:
        raise ValueError("Staging table must be project.dataset.table")

    project, dataset, table = parts

    if project != ALLOWED_PROJECT or dataset != ALLOWED_DATASET:
        raise ValueError("Staging table must be in marts_dev")

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError("Invalid staging table name")

    if not table.startswith("news_tags_stage_"):
        raise ValueError("Unexpected staging table name")

    if staging_table == target_table:
        raise ValueError("Staging and target tables must differ")

    fields = [field.name for field in NEWS_TAG_SCHEMA]

    partition_keys = ", ".join(KEY_FIELDS)

    join_condition = " AND\n    ".join(
        f"T.{field} = S.{field}"
        for field in KEY_FIELDS
    )

    columns = ", ".join(fields)

    values = ", ".join(
        f"S.{field}" for field in fields
    )

    update_fields = [
        field
        for field in fields
        if field not in KEY_FIELDS
    ]

    updates = ",\n    ".join(
        f"{field} = S.{field}"
        for field in update_fields
    )

    return f"""
MERGE `{target_table}` AS T
USING (
  SELECT * EXCEPT (_row_number)
  FROM (
    SELECT
      *,
      ROW_NUMBER() OVER (
        PARTITION BY {partition_keys}
        ORDER BY processed_at DESC
      ) AS _row_number
    FROM `{staging_table}`
  )
  WHERE _row_number = 1
) AS S
ON
    {join_condition}
WHEN MATCHED
  AND T.status = 'error'
  AND S.status != 'error'
THEN UPDATE SET
    {updates}
WHEN NOT MATCHED THEN
  INSERT ({columns})
  VALUES ({values})
""".strip()
