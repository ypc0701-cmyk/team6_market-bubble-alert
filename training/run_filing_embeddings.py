"""Bounded SEC filing embedding pipeline.

Read-only inspection first. Embedding execution and persistence
will be enabled after schema and credential validation.
"""

import argparse
import math

from google.api_core.exceptions import NotFound
from google.cloud import bigquery
from google.genai import types

from filing_embedding_store import (
    SCHEMA,
    build_row,
    write_embeddings,
)

PROJECT = "market-bubble-alert"
SOURCE = f"{PROJECT}.raw.filing_chunks"
TARGET = f"{PROJECT}.ai_datasets.filing_embeddings"

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIMENSIONS = 768
MAX_BATCH = 50

SOURCE_FIELDS = (
    "ticker",
    "cik",
    "form",
    "accession_no",
    "filing_date",
    "report_date",
    "section",
    "chunk_index",
    "chunk_text",
    "source_url",
)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Inspect bounded SEC filing embedding batches."
    )

    parser.add_argument(
        "--ticker",
        help="Optional stock ticker, e.g. NVDA.",
    )
    parser.add_argument(
        "--form",
        choices=["10-K", "10-Q", "20-F"],
        help="Optional SEC filing type.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=5,
        help="Number of chunks to inspect (1-50).",
    )
    parser.add_argument(
        "--section",
        choices=["risk", "mda"],
        help="Limit selection to Risk Factors or MD&A passages.",
    )

    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--allow-prod-write", action="store_true")
    parser.add_argument(
        "--max-embedding-requests",
        type=int,
        default=0,
        help="Maximum paid requests; required for execution.",
    )

    args = parser.parse_args(argv)

    if args.execute:
        if not args.allow_prod_write:
            parser.error("--execute requires --allow-prod-write")
        if not 1 <= args.max_embedding_requests <= MAX_BATCH:
            parser.error(
                "--execute requires --max-embedding-requests between 1 and 50"
            )
    elif args.allow_prod_write or args.max_embedding_requests:
        parser.error(
            "Embedding budget and write permission require --execute"
        )

    if not 1 <= args.limit <= MAX_BATCH:
        parser.error("--limit must be between 1 and 50")

    if args.ticker:
        args.ticker = args.ticker.strip().upper()
        if not args.ticker.isalnum() or len(args.ticker) > 10:
            parser.error("Invalid ticker")

    return args


def target_exists(client):
    try:
        client.get_table(TARGET)
        return True
    except NotFound:
        return False


def fetch_chunks(client, args):
    exists = target_exists(client)

    completed_filter = ""

    if exists:
        completed_filter = f"""
        AND NOT EXISTS (
            SELECT 1
            FROM `{TARGET}` AS e
            WHERE e.ticker = s.ticker
              AND e.accession_no = s.accession_no
              AND e.chunk_index = s.chunk_index
              AND e.embedding_model = @model
              AND e.embedding_dimensions = @dimensions
        )
        """

    fields = ", ".join(SOURCE_FIELDS)

    sql = f"""
    WITH source_rows AS (
        SELECT
            {fields},
            ROW_NUMBER() OVER (
                PARTITION BY ticker, accession_no, chunk_index
                ORDER BY ingested_at DESC
            ) AS rn
        FROM `{SOURCE}`
        WHERE chunk_text IS NOT NULL
          AND TRIM(chunk_text) != ''
          AND ticker IS NOT NULL
          AND accession_no IS NOT NULL
          AND chunk_index IS NOT NULL
          AND (@ticker IS NULL OR ticker = @ticker)
          AND (@form IS NULL OR form = @form)
          AND (
              @section IS NULL
              OR (
                  @section = 'risk'
                  AND (
                      LOWER(COALESCE(section, '')) LIKE '%risk factors%'
                      OR STARTS_WITH(
                          LOWER(TRIM(COALESCE(section, ''))),
                          'item 1a'
                      )
                  )
              )
              OR (
                  @section = 'mda'
                  AND LOWER(COALESCE(section, ''))
                      LIKE '%discussion and analysis%'
              )
          )
    )
    SELECT
        {fields}
    FROM source_rows AS s
    WHERE s.rn = 1
    {completed_filter}
    ORDER BY
        s.ticker,
        s.accession_no,
        s.chunk_index
    LIMIT @limit
    """

    config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter(
                "ticker", "STRING", args.ticker
            ),
            bigquery.ScalarQueryParameter(
                "form", "STRING", args.form
            ),
            bigquery.ScalarQueryParameter(
                "section", "STRING", args.section
            ),
            bigquery.ScalarQueryParameter(
                "model", "STRING", EMBEDDING_MODEL
            ),
            bigquery.ScalarQueryParameter(
                "dimensions", "INT64", EMBEDDING_DIMENSIONS
            ),
            bigquery.ScalarQueryParameter(
                "limit", "INT64", args.limit
            ),
        ]
    )

    result = client.query(
        sql,
        job_config=config,
        location="US",
    ).result()

    return [dict(row.items()) for row in result], exists



def validate_target_schema(client):
    """Verify destination before any paid embedding calls."""
    table = client.get_table(TARGET)

    aliases = {
        "FLOAT64": "FLOAT",
        "INT64": "INTEGER",
        "BOOL": "BOOLEAN",
    }

    def normalized(fields):
        return {
            f.name: (
                aliases.get(f.field_type, f.field_type),
                f.mode,
            )
            for f in fields
        }

    if normalized(SCHEMA) != normalized(table.schema):
        raise ValueError("Production embedding schema mismatch")


def embed_document(client, text):
    """Request exactly one 768-dimensional document embedding."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Document text is missing")

    response = client.models.embed_content(
        model=EMBEDDING_MODEL,
        contents=text,
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_DOCUMENT",
            output_dimensionality=EMBEDDING_DIMENSIONS,
        ),
    )

    embeddings = getattr(response, "embeddings", None)

    if embeddings is None or len(embeddings) != 1:
        raise ValueError("Expected exactly one embedding response")

    values = getattr(embeddings[0], "values", None)

    if values is None or len(values) != EMBEDDING_DIMENSIONS:
        raise ValueError("Unexpected embedding dimensions")

    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        for v in values
    ):
        raise ValueError("Embedding contains invalid numbers")

    return list(values)


def main(argv=None):
    args = parse_args(argv)
    client = bigquery.Client(project=PROJECT)

    rows, exists = fetch_chunks(client, args)

    print("SOURCE:", SOURCE)
    print("TARGET:", TARGET)
    print("TARGET EXISTS:", exists)
    print("MODEL:", EMBEDDING_MODEL)
    print("VECTOR DIMENSIONS:", EMBEDDING_DIMENSIONS)
    print("SELECTED CHUNKS:", len(rows))

    keys = set()
    for row in rows:
        key = (
            row["ticker"],
            row["accession_no"],
            row["chunk_index"],
        )
        if key in keys:
            raise ValueError(f"Duplicate chunk key: {key}")
        keys.add(key)

    if not args.execute:
        print("MODE: READ ONLY")
        for row in rows:
            print(
                f"{row['ticker']} | {row['form']} | "
                f"{row['accession_no']} | "
                f"chunk={row['chunk_index']} | "
                f"chars={len(row['chunk_text'])}"
            )
        print("EMBEDDING REQUESTS: 0")
        print("BIGQUERY WRITES: 0")
        return

    if not exists:
        raise RuntimeError(
            "Production embedding table is missing. "
            "No paid requests made."
        )

    validate_target_schema(client)

    if len(rows) > args.max_embedding_requests:
        raise RuntimeError(
            f"Selected {len(rows)} chunks, but the paid-request "
            f"limit is {args.max_embedding_requests}."
        )

    if not rows:
        print("No new filing chunks to embed.")
        return

    # Create the Vertex client only after all preflight checks pass.
    from google import genai

    gemini = genai.Client(
        vertexai=True,
        project=PROJECT,
        location="global",
    )

    # One source chunk per request. Save each successful result
    # immediately, so successful chunks are skipped on later runs.
    completed = 0

    for chunk in rows:
        vector = embed_document(
            gemini,
            chunk["chunk_text"],
        )
        output = build_row(chunk, vector)

        outcome = write_embeddings(
            [output],
            client=client,
            allow_prod_write=True,
        )

        completed += 1
        print(
            f"SAVED {completed}/{len(rows)}: "
            f"{chunk['ticker']} "
            f"{chunk['accession_no']} "
            f"chunk={chunk['chunk_index']} "
            f"affected={outcome['affected_rows']}",
            flush=True,
        )

    print("EMBEDDING REQUESTS:", completed)
    print("SAVED CHUNKS:", completed)


if __name__ == "__main__":
    from airflow_credentials import phase3_credentials

    with phase3_credentials():
        main()
