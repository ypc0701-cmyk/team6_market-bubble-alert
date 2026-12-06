"""Display the latest checked weekly brief; no model calls."""
import json
import logging

import streamlit as st
from google.cloud import bigquery

LOGGER = logging.getLogger(__name__)
PROJECT = "market-bubble-alert"

st.set_page_config(page_title="Weekly bubble brief", layout="wide")
st.title("Weekly state of the bubble")
st.caption("AI-generated summary of warehouse data. Review the supporting facts below.")


@st.cache_data(ttl=60)
def load_brief():
    client = bigquery.Client(project=PROJECT)
    try:
        job = client.query(
            """
            SELECT brief_date, generated_at, title, brief_markdown,
                   facts_json, model, prompt_version
            FROM `market-bubble-alert.marts.weekly_briefs`
            WHERE fact_check_passed = TRUE
            ORDER BY generated_at DESC
            LIMIT 1
            """,
            location="US",
            job_config=bigquery.QueryJobConfig(
                maximum_bytes_billed=1_000_000_000
            ),
        )
        rows = list(job.result(timeout=30))
        return dict(rows[0].items()) if rows else None
    finally:
        client.close()


if st.button("Refresh brief"):
    load_brief.clear()

try:
    brief = load_brief()
except Exception:
    LOGGER.exception("Weekly brief could not be loaded")
    st.error("The weekly brief could not be loaded. Check table availability and read permissions.")
    st.stop()

if brief is None:
    st.info("No brief has passed the numeric checks yet.")
    st.stop()

st.write(f"Brief date: {brief['brief_date']}")
st.caption(f"Generated: {brief['generated_at']}")
st.caption(
    f"Model: {brief['model']} · Prompt: {brief['prompt_version']}"
)

markdown = brief.get("brief_markdown")
if markdown:
    st.markdown(markdown, unsafe_allow_html=False)
else:
    st.warning("The selected brief has no text.")

with st.expander("Show the supporting data"):
    facts = brief.get("facts_json")
    try:
        if isinstance(facts, str):
            facts = json.loads(facts)
        if isinstance(facts, (dict, list)):
            st.json(facts)
        else:
            st.info("Supporting facts are unavailable.")
    except (ValueError, TypeError):
        st.warning("Supporting facts could not be parsed.")

st.caption(
    "This brief passed the pipeline's numeric checks. "
    "That does not independently verify every interpretation or causal claim. "
    "The brief describes its displayed date and is not a live market reading."
)
