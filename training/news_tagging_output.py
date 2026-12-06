"""BigQuery output contract for Phase 3 news tagging."""



from datetime import datetime, timezone



from google.cloud import bigquery



MODEL_VERSION = "gemini-3.5-flash-lite"

PROMPT_VERSION = "news-v4"



NEWS_TAG_SCHEMA = [

    bigquery.SchemaField("ticker", "STRING", mode="REQUIRED"),

    bigquery.SchemaField("news_id", "INTEGER", mode="REQUIRED"),

    bigquery.SchemaField("model_version", "STRING", mode="REQUIRED"),

    bigquery.SchemaField("prompt_version", "STRING", mode="REQUIRED"),

    bigquery.SchemaField("headline", "STRING"),

    bigquery.SchemaField("published_date", "DATE"),

    bigquery.SchemaField("prefilter_decision", "STRING"),

    bigquery.SchemaField("match_source", "STRING"),

    bigquery.SchemaField("status", "STRING", mode="REQUIRED"),

    bigquery.SchemaField("company_relevant", "BOOLEAN"),

    bigquery.SchemaField("event_type", "STRING"),

    bigquery.SchemaField("sentiment", "STRING"),

    bigquery.SchemaField("confidence", "FLOAT"),

    bigquery.SchemaField("explanation", "STRING"),

    bigquery.SchemaField("error_message", "STRING"),

    bigquery.SchemaField("processed_at", "TIMESTAMP", mode="REQUIRED"),

]





def result_to_row(record, result):

    """Convert a tagged or skipped headline into a BigQuery row."""

    if str(record["ticker"]).strip().upper() != result.ticker:

        raise ValueError("Ticker mismatch between source and result")



    if str(record["headline"]).strip() != result.headline:

        raise ValueError("Headline mismatch between source and result")



    tag = result.tag



    return {

        "ticker": result.ticker,

        "news_id": int(record["news_id"]),

        "model_version": (result.model_version or MODEL_VERSION),

        "prompt_version": PROMPT_VERSION,

        "headline": result.headline,

        "published_date": (

            str(record["published_date"])

            if record.get("published_date") is not None

            else None

        ),

        "prefilter_decision": result.prefilter_decision,

        "match_source": result.match_source,

        "status": result.status,

        "company_relevant": (

            tag.company_relevant if tag else None

        ),

        "event_type": (

            tag.event_type.value if tag else None

        ),

        "sentiment": (

            tag.sentiment.value if tag else None

        ),

        "confidence": (

            tag.confidence if tag else None

        ),

        "explanation": (

            tag.explanation if tag else None

        ),

        "error_message": result.error,

        "processed_at": datetime.now(timezone.utc).isoformat(),

    }
