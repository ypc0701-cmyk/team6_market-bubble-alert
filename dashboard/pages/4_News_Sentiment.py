"""Read-only production news-tag preview; no Gemini calls."""
import logging
from datetime import timedelta

import pandas as pd
import streamlit as st
from google.cloud import bigquery

LOGGER = logging.getLogger(__name__)

st.set_page_config(page_title="News sentiment", layout="wide")
st.title("Company news sentiment")
st.caption(
    "AI labels describe sentiment toward each company, not predicted stock returns. "
    "This page reads saved results and makes no Gemini calls."
)

QUERY = """
WITH latest_tags AS (
  SELECT *
  FROM `market-bubble-alert.ai_datasets.news_tags`
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY ticker, news_id ORDER BY processed_at DESC
  ) = 1
),
latest_news AS (
  SELECT ticker, news_id, summary, source, url
  FROM `market-bubble-alert.raw.news_items`
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY ticker, news_id ORDER BY ingested_at DESC
  ) = 1
)
SELECT
  t.ticker, t.news_id, t.published_date, t.headline,
  t.status, t.company_relevant, t.sentiment, t.event_type,
  t.model_version, t.prompt_version, t.processed_at,
  n.summary, n.source, n.url
FROM latest_tags t
LEFT JOIN latest_news n USING (ticker, news_id)
WHERE t.published_date BETWEEN @start_date AND @end_date
ORDER BY t.published_date DESC, t.processed_at DESC, t.ticker, t.news_id
LIMIT 1001
"""


@st.cache_data(ttl=60)
def load_news(start_date, end_date):
    client = bigquery.Client(project="market-bubble-alert")
    try:
        config = bigquery.QueryJobConfig(
            maximum_bytes_billed=1_000_000_000,
            query_parameters=[
                bigquery.ScalarQueryParameter("start_date", "DATE", start_date),
                bigquery.ScalarQueryParameter("end_date", "DATE", end_date),
            ],
        )
        rows = list(
            client.query(QUERY, location="US", job_config=config)
            .result(timeout=30)
        )
        return pd.DataFrame([dict(row.items()) for row in rows])
    finally:
        client.close()


end_default = pd.Timestamp.now(tz="America/New_York").date()
dates = st.date_input(
    "News publication dates",
    value=(end_default - timedelta(days=30), end_default),
)

if len(dates) != 2:
    st.info("Choose both a start date and an end date.")
    st.stop()

if st.button("Refresh saved results"):
    load_news.clear()

try:
    data = load_news(dates[0], dates[1])
except Exception:
    LOGGER.exception("Production news-tag read failed")
    st.error(
        "News labels are unavailable. Check production tables and runtime permissions. "
        "No dummy data is substituted."
    )
    st.stop()

if data.empty:
    st.info("No processed news records were found for these dates.")
    st.stop()

if len(data) > 1000:
    st.warning(
        "This preview shows the latest 1,000 processed records in the date range. "
        "All counts and company options below refer to those records."
    )
    data = data.head(1000).copy()

companies = st.multiselect(
    "Companies — options reflect processed records in this preview",
    options=sorted(data.ticker.dropna().unique()),
)
if companies:
    data = data.loc[data.ticker.isin(companies)].copy()

tagged = data.status.eq("tagged")
relevant = data.company_relevant.eq(True).fillna(False)
valid_sentiment = data.sentiment.isin(["positive", "neutral", "negative"])
eligible = data.loc[tagged & relevant & valid_sentiment].copy()
skipped = data.status.fillna("").str.startswith("skipped")
other = ~(tagged | skipped)

st.warning(
    "Limited production sample. These counts describe available processed records, "
    "not all company news or market-wide sentiment. "
    "Skipped and missing labels are not neutral."
)

cols = st.columns(4)
cols[0].metric("Processed records", len(data))
cols[1].metric("Relevant sentiment labels", len(eligible))
cols[2].metric("Skipped", int(skipped.sum()))
cols[3].metric("Other / failed status", int(other.sum()))

latest = pd.to_datetime(data.processed_at, utc=True, errors="coerce").max()
if pd.notna(latest):
    st.caption(f"Latest processing time in selection: {latest.isoformat()}")

st.subheader("Sentiment counts")
counts = eligible.sentiment.value_counts()
cols = st.columns(3)
for col, sentiment in zip(cols, ["positive", "neutral", "negative"]):
    col.metric(sentiment.title(), int(counts.get(sentiment, 0)))

st.subheader("Relevant, successfully labeled news")
if eligible.empty:
    st.info("No relevant news with a recognized sentiment label in this selection.")
else:
    st.dataframe(
        eligible[
            [
                "published_date", "ticker", "sentiment", "event_type",
                "source", "url", "headline", "summary",
            ]
        ],
        hide_index=True,
        use_container_width=True,
        column_config={
            "url": st.column_config.LinkColumn("Source link", display_text="Open source")
        },
    )

with st.expander("Processing details — including skipped records"):
    st.dataframe(
        data[
            [
                "ticker", "news_id", "status", "company_relevant",
                "sentiment", "model_version", "prompt_version", "processed_at",
            ]
        ],
        hide_index=True,
        use_container_width=True,
    )

st.caption(
    "Records are matched by ticker and news ID, using the latest processing result. "
    "AI labels can be wrong; review the linked source. "
    "Companies without processed records are not represented."
)
