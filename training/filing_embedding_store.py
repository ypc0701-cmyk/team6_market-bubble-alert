"""Validated, guarded BigQuery storage for SEC filing embeddings."""

import hashlib
import math
import re
from datetime import datetime, timezone
from uuid import uuid4

from google.cloud import bigquery

PROJECT = "market-bubble-alert"
DATASET = "ai_datasets"
TARGET = f"{PROJECT}.{DATASET}.filing_embeddings"
MODEL = "gemini-embedding-001"
DIMENSIONS = 768

SCHEMA = [
    bigquery.SchemaField("ticker", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("accession_no", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("chunk_index", "INTEGER", mode="REQUIRED"),
    bigquery.SchemaField("embedding_model", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("embedding_dimensions", "INTEGER", mode="REQUIRED"),
    bigquery.SchemaField("source_hash", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("cik", "INTEGER"),
    bigquery.SchemaField("form", "STRING"),
    bigquery.SchemaField("filing_date", "DATE"),
    bigquery.SchemaField("report_date", "DATE"),
    bigquery.SchemaField("section", "STRING"),
    bigquery.SchemaField("chunk_text", "STRING"),
    bigquery.SchemaField("source_url", "STRING"),
    bigquery.SchemaField("embedding", "FLOAT64", mode="REPEATED"),
    bigquery.SchemaField("embedded_at", "TIMESTAMP", mode="REQUIRED"),
]

KEY_FIELDS = (
    "ticker",
    "accession_no",
    "chunk_index",
    "embedding_model",
    "embedding_dimensions",
)


def source_hash(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Filing chunk text must be nonempty")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_row(chunk, vector):
    """Serialize one SEC chunk and its embedding for BigQuery."""
    if len(vector) != DIMENSIONS:
        raise ValueError(
            f"Expected {DIMENSIONS} dimensions, got {len(vector)}"
        )

    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        for v in vector
    ):
        raise ValueError("Embedding contains invalid numeric values")

    row = {
        "ticker": str(chunk["ticker"]).strip().upper(),
        "accession_no": str(chunk["accession_no"]).strip(),
        "chunk_index": int(chunk["chunk_index"]),
        "embedding_model": MODEL,
        "embedding_dimensions": DIMENSIONS,
        "source_hash": source_hash(chunk["chunk_text"]),
        "cik": chunk.get("cik"),
        "form": chunk.get("form"),
        "filing_date": str(chunk["filing_date"])
        if chunk.get("filing_date") is not None else None,
        "report_date": str(chunk["report_date"])
        if chunk.get("report_date") is not None else None,
        "section": chunk.get("section"),
        "chunk_text": chunk["chunk_text"],
        "source_url": chunk.get("source_url"),
        "embedding": [float(v) for v in vector],
        "embedded_at": datetime.now(timezone.utc).isoformat(),
    }

    if not row["ticker"] or not row["accession_no"]:
        raise ValueError("Incomplete filing identity")
    if row["chunk_index"] < 0:
        raise ValueError("Invalid chunk index")

    return row


def validate_rows(rows):
    if not rows or len(rows) > 50:
        raise ValueError("Embedding batch must contain 1-50 rows")

    fields = {field.name for field in SCHEMA}
    seen = set()

    for row in rows:
        if set(row) != fields:
            raise ValueError("Embedding row schema mismatch")

        key = tuple(row[field] for field in KEY_FIELDS)

        if any(v is None or v == "" for v in key):
            raise ValueError("Incomplete embedding key")
        if key in seen:
            raise ValueError(f"Duplicate embedding key: {key}")
        seen.add(key)

        if row["embedding_model"] != MODEL:
            raise ValueError("Unexpected embedding model")
        if row["embedding_dimensions"] != DIMENSIONS:
            raise ValueError("Unexpected vector dimension metadata")

        if row["source_hash"] != source_hash(row["chunk_text"]):
            raise ValueError("Source hash mismatch")

        if len(row["embedding"]) != DIMENSIONS:
            raise ValueError("Embedding dimension mismatch")

        if any(
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            for v in row["embedding"]
        ):
            raise ValueError("Invalid vector")

    return len(rows)


def build_merge_sql(staging):
    """Build an allowlisted MERGE, never interpolate user input."""
    prefix = f"{PROJECT}.{DATASET}.filing_embeddings_stage_"

    if not staging.startswith(prefix):
        raise ValueError("Unapproved staging table")

    suffix = staging[len(prefix):]

    if not re.fullmatch(r"[0-9a-f]{32}", suffix):
        raise ValueError("Invalid staging table identifier")

    keys = " AND ".join(
        f"T.{field} = S.{field}" for field in KEY_FIELDS
    )
    fields = [field.name for field in SCHEMA]
    columns = ", ".join(fields)
    values = ", ".join(f"S.{f}" for f in fields)

    updates = ", ".join(
        f"{field} = S.{field}"
        for field in fields if field not in KEY_FIELDS
    )

    return f"""
MERGE `{TARGET}` T
USING `{staging}` S
ON {keys}
WHEN MATCHED AND T.source_hash != S.source_hash
THEN UPDATE SET {updates}
WHEN NOT MATCHED THEN
  INSERT ({columns}) VALUES ({values})
""".strip()


def write_embeddings(rows, *, client, allow_prod_write=False):
    """Write validated vectors; production authorization is mandatory."""

    if not allow_prod_write:
        raise PermissionError(
            "Explicit allow_prod_write=True is required"
        )

    validate_rows(rows)

    if client.project != PROJECT:
        raise ValueError("Unexpected BigQuery project")

    table = client.get_table(TARGET)

    def normalized_schema(fields):
        aliases = {
            "FLOAT64": "FLOAT",
            "INT64": "INTEGER",
            "BOOL": "BOOLEAN",
        }
        return {
            field.name: (
                aliases.get(field.field_type, field.field_type),
                field.mode,
            )
            for field in fields
        }

    if normalized_schema(SCHEMA) != normalized_schema(table.schema):
        raise ValueError("Production embedding schema mismatch")

    staging = (
        f"{PROJECT}.{DATASET}."
        f"filing_embeddings_stage_{uuid4().hex}"
    )

    try:
        config = bigquery.LoadJobConfig(
            schema=SCHEMA,
            write_disposition=bigquery.WriteDisposition.WRITE_EMPTY,
        )

        client.load_table_from_json(
            rows,
            staging,
            job_config=config,
            location="US",
        ).result()

        job = client.query(
            build_merge_sql(staging),
            location="US",
        )
        job.result()

        return {
            "source_rows": len(rows),
            "affected_rows": job.num_dml_affected_rows,
            "target": TARGET,
        }

    finally:
        client.delete_table(staging, not_found_ok=True)
