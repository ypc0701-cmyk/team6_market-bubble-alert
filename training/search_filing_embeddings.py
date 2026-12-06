"""Search SEC filings with Vertex AI query embeddings and BigQuery VECTOR_SEARCH."""

import argparse
import math

from google.cloud import bigquery
from google.genai import types

from filing_embedding_store import DIMENSIONS, MODEL, PROJECT, TARGET


def embed_question(gemini, question):
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Question must not be empty")

    response = gemini.models.embed_content(
        model=MODEL,
        contents=question.strip(),
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_QUERY",
            output_dimensionality=DIMENSIONS,
        ),
    )

    embeddings = getattr(response, "embeddings", None)
    if not embeddings or len(embeddings) != 1:
        raise ValueError("Expected one query embedding")

    vector = getattr(embeddings[0], "values", None)
    if vector is None or len(vector) != DIMENSIONS:
        raise ValueError("Invalid query embedding dimensions")

    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        for v in vector
    ):
        raise ValueError("Invalid query embedding values")

    return [float(v) for v in vector]


def search_by_vector(bq, vector, *, ticker=None, top_k=5):
    """Return relevant SEC chunks with original source references."""
    if not 1 <= top_k <= 10:
        raise ValueError("top_k must be between 1 and 10")

    if len(vector) != DIMENSIONS or any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        for v in vector
    ):
        raise ValueError("Invalid search vector")

    if ticker is not None:
        ticker = ticker.strip().upper()
        if not ticker.isalnum() or len(ticker) > 10:
            raise ValueError("Invalid ticker")

    # Filter the base before finding nearest neighbors, rather
    # than filtering the results afterward.
    sql = f"""
    SELECT
        base.ticker,
        base.accession_no,
        base.chunk_index,
        base.form,
        base.filing_date,
        base.section,
        base.chunk_text,
        base.source_url,
        distance
    FROM VECTOR_SEARCH(
        (
            SELECT *
            FROM `{TARGET}`
            WHERE embedding_model = @model
              AND embedding_dimensions = @dimensions
              AND (@ticker IS NULL OR ticker = @ticker)
        ),
        'embedding',
        (SELECT @query_embedding AS embedding),
        'embedding',
        top_k => {int(top_k)},
        distance_type => 'COSINE'
    )
    ORDER BY distance ASC
    """

    config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("model", "STRING", MODEL),
            bigquery.ScalarQueryParameter(
                "dimensions", "INT64", DIMENSIONS
            ),
            bigquery.ScalarQueryParameter("ticker", "STRING", ticker),
            bigquery.ArrayQueryParameter(
                "query_embedding", "FLOAT64", vector
            ),
        ]
    )

    results = bq.query(
        sql, job_config=config, location="US"
    ).result()

    return [dict(row.items()) for row in results]


def search_filings(question, *, ticker=None, top_k=5):
    """Embed one question and search saved SEC document vectors."""
    from google import genai

    gemini = genai.Client(
        vertexai=True,
        project=PROJECT,
        location="global",
    )
    bq = bigquery.Client(project=PROJECT)

    vector = embed_question(gemini, question)
    return search_by_vector(
        bq, vector, ticker=ticker, top_k=top_k
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--question", required=True)
    parser.add_argument("--ticker")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Authorize one paid query-embedding request",
    )

    args = parser.parse_args()

    if not 1 <= args.top_k <= 10:
        parser.error("--top-k must be between 1 and 10")

    if not args.execute:
        print("MODE: READ ONLY")
        print("QUESTION:", args.question)
        print("TICKER:", args.ticker or "ALL")
        print("TOP K:", args.top_k)
        print("GEMINI REQUESTS: 0")
        print("BIGQUERY SEARCHES: 0")
        return

    matches = search_filings(
        args.question,
        ticker=args.ticker,
        top_k=args.top_k,
    )

    print("MATCHES:", len(matches))

    for item in matches:
        print(
            f"\n{item['ticker']} | {item['form']} | "
            f"chunk {item['chunk_index']}"
        )
        print("SECTION:", item["section"])
        print("COSINE DISTANCE:", item["distance"])
        print("SOURCE:", item["source_url"])
        print("TEXT:", str(item["chunk_text"])[:500])


if __name__ == "__main__":
    main()
