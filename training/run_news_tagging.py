"""Bounded news tagging from BigQuery, read-only unless explicitly enabled."""

import argparse
from datetime import date

from google.cloud import bigquery
from google.api_core.exceptions import NotFound

from gemini_news_tagger import DEFAULT_MODEL
from news_relevance import COMPANY_ALIASES, RelevanceDecision, prefilter_news_item
from news_tagging_batch import tag_headlines
from news_tagging_output import NEWS_TAG_SCHEMA, PROMPT_VERSION
from news_tagging_writer import PRODUCTION_TARGET, write_news_tags

PROJECT = "market-bubble-alert"
SOURCE = f"{PROJECT}.raw.news_items"
TARGET = PRODUCTION_TARGET
MAX_BATCH = 50

# Matches the 18 tickers currently supported by the relevance prefilter.
COMPANY_NAMES = {
    "NVDA": "NVIDIA",
    "MSFT": "Microsoft",
    "GOOGL": "Alphabet",
    "META": "Meta Platforms",
    "AMZN": "Amazon",
    "AVGO": "Broadcom",
    "ORCL": "Oracle",
    "CRWV": "CoreWeave",
    "NBIS": "Nebius",
    "IREN": "IREN",
    "APLD": "Applied Digital",
    "WULF": "TeraWulf",
    "CIFR": "Cipher Mining",
    "SMCI": "Super Micro Computer",
    "AI": "C3.ai",
    "SOUN": "SoundHound AI",
    "BBAI": "BigBear.ai",
    "SPCX": "SPCX",
}

assert set(COMPANY_NAMES) == set(COMPANY_ALIASES)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Select or classify bounded company-news batches."
    )
    parser.add_argument("--since", type=date.fromisoformat)
    parser.add_argument("--news-ids", nargs="+", type=int)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--allow-prod-write", action="store_true")
    parser.add_argument(
        "--max-gemini-requests",
        type=int,
        default=0,
        help="Explicit maximum paid requests, required for --execute.",
    )

    args = parser.parse_args(argv)

    if not args.since and not args.news_ids:
        parser.error("--since or --news-ids is required")

    if not 1 <= args.limit <= MAX_BATCH:
        parser.error("--limit must be between 1 and 50")

    if args.news_ids and len(args.news_ids) > MAX_BATCH:
        parser.error("At most 50 news IDs are allowed")

    if args.execute:
        if not args.allow_prod_write:
            parser.error("--execute requires --allow-prod-write")
        if not 1 <= args.max_gemini_requests <= MAX_BATCH:
            parser.error(
                "--execute requires --max-gemini-requests between 1 and 50"
            )
    elif args.allow_prod_write or args.max_gemini_requests:
        parser.error(
            "Write authorization and Gemini budget require --execute"
        )

    return args


def target_exists(client):
    try:
        client.get_table(TARGET)
        return True
    except NotFound:
        return False


def validate_production_schema(client):
    """Fail before any paid Gemini calls if the table is unsuitable."""
    table = client.get_table(TARGET)

    expected = {
        f.name: (f.field_type, f.mode)
        for f in NEWS_TAG_SCHEMA
    }
    actual = {
        f.name: (f.field_type, f.mode)
        for f in table.schema
    }

    if actual != expected:
        raise ValueError(
            "Production news_tags schema does not match NEWS_TAG_SCHEMA"
        )


def fetch_records(client, args):
    exists = target_exists(client)

    # A finished result for this prompt is not reclassified, even if
    # Vertex reports a more specific model revision than requested.
    # Deliberately changing models requires a new prompt_version.
    completed_filter = ""
    if exists:
        completed_filter = f"""
          AND NOT EXISTS (
              SELECT 1
              FROM `{TARGET}` AS t
              WHERE t.ticker = s.ticker
                AND t.news_id = s.news_id
                AND t.prompt_version = @prompt_version
                AND t.status IN (
                    'tagged',
                    'skipped_no_explicit_match'
                )
          )
        """

    sql = f"""
    WITH latest AS (
        SELECT
            ticker, news_id, headline, summary,
            published_date, ingested_at,
            ROW_NUMBER() OVER (
                PARTITION BY ticker, news_id
                ORDER BY ingested_at DESC
            ) AS rn
        FROM `{SOURCE}`
        WHERE ticker IS NOT NULL
          AND news_id IS NOT NULL
          AND headline IS NOT NULL
          AND TRIM(headline) != ''
          AND (@since IS NULL OR published_date >= @since)
          AND (
              @use_ids = FALSE
              OR news_id IN UNNEST(@news_ids)
          )
    )
    SELECT s.ticker, s.news_id, s.headline,
           s.summary, s.published_date
    FROM latest AS s
    WHERE s.rn = 1
    {completed_filter}
    ORDER BY s.published_date DESC, s.news_id DESC, s.ticker
    LIMIT @batch_limit
    """

    params = [
        bigquery.ScalarQueryParameter("since", "DATE", args.since),
        bigquery.ScalarQueryParameter(
            "use_ids", "BOOL", bool(args.news_ids)
        ),
        bigquery.ArrayQueryParameter(
            "news_ids", "INT64", args.news_ids or []
        ),
        bigquery.ScalarQueryParameter(
            "prompt_version", "STRING", PROMPT_VERSION
        ),
        bigquery.ScalarQueryParameter(
            "batch_limit", "INT64", args.limit
        ),
    ]

    config = bigquery.QueryJobConfig(query_parameters=params)
    result = client.query(
        sql, job_config=config, location="US"
    ).result()

    return [dict(row.items()) for row in result], exists


def count_candidates(records):
    count = 0
    for record in records:
        ticker = str(record["ticker"]).upper()
        if ticker not in COMPANY_NAMES:
            raise ValueError(f"Unsupported ticker: {ticker}")

        match = prefilter_news_item(
            ticker, record["headline"], record.get("summary")
        )
        if match.decision != RelevanceDecision.no_explicit_match:
            count += 1

    return count


def main(argv=None):
    args = parse_args(argv)
    bq = bigquery.Client(project=PROJECT)

    records, exists = fetch_records(bq, args)
    candidates = count_candidates(records)

    print("SOURCE:", SOURCE)
    print("TARGET:", TARGET)
    print("TARGET EXISTS:", exists)
    print("SELECTED:", len(records))
    print("GEMINI CANDIDATES:", candidates)
    print("REQUESTED MODEL:", DEFAULT_MODEL)
    print("PROMPT VERSION:", PROMPT_VERSION)

    if not args.execute:
        print("MODE: READ ONLY")
        for record in records:
            print(
                f"{record['ticker']} | {record['news_id']} | "
                f"{str(record['headline'])[:90]}"
            )
        print("GEMINI REQUESTS: 0")
        print("BIGQUERY WRITES: 0")
        return

    if not exists:
        raise RuntimeError(
            "Production news_tags table is missing. "
            "Refusing paid Gemini calls."
        )

    validate_production_schema(bq)

    if candidates > args.max_gemini_requests:
        raise RuntimeError(
            f"Refusing {candidates} Gemini requests; explicit "
            f"budget is {args.max_gemini_requests}."
        )

    if not records:
        print("Nothing to process.")
        return

    # Do not instantiate the Gemini client until all safety checks pass.
    from google import genai
    gemini = genai.Client(
        vertexai=True,
        project=PROJECT,
        location="global",
    )

    results, stats = tag_headlines(
        client=gemini,
        records=records,
        company_names=COMPANY_NAMES,
        model=DEFAULT_MODEL,
    )

    # Do not silently persist incomplete batches.
    if stats.get("errors", 0):
        raise RuntimeError(
            f"{stats['errors']} Gemini classification errors; "
            "no BigQuery rows written."
        )

    from news_tagging_output import result_to_row
    rows = [
        result_to_row(record, result)
        for record, result in zip(records, results)
    ]

    outcome = write_news_tags(
        rows,
        client=bq,
        target_table=TARGET,
        allow_prod_write=True,
    )

    print("CLASSIFICATION STATS:", stats)
    print("BIGQUERY WRITE RESULT:", outcome)


if __name__ == "__main__":
    from airflow_credentials import phase3_credentials

    with phase3_credentials():
        main()
