from pathlib import Path
from unittest.mock import Mock

import pytest
import streamlit as st
from google.cloud import bigquery
from streamlit.testing.v1 import AppTest

PAGE = Path(__file__).resolve().parents[1] / "pages" / "4_News_Sentiment.py"


@pytest.fixture
def run_page(monkeypatch):
    st.cache_data.clear()

    def run(rows=None, fail=False):
        client = Mock()
        if fail:
            client.query.side_effect = RuntimeError("Warehouse unavailable")
        else:
            client.query.return_value.result.return_value = rows or []
        monkeypatch.setattr(bigquery, "Client", Mock(return_value=client))
        app = AppTest.from_file(str(PAGE)).run(timeout=30)
        client.close.assert_called_once()
        return app, client

    yield run
    st.cache_data.clear()


def sample_rows():
    today = __import__("datetime").date.today()
    common = {
        "published_date": today,
        "processed_at": "2026-12-06T03:38:40+00:00",
        "model_version": "test-model",
        "prompt_version": "test-prompt",
        "summary": "Test summary",
        "source": "Test source",
        "url": "https://example.com/news",
    }
    return [
        dict(
            common, ticker="ORCL", news_id=1, headline="Oracle earnings",
            status="tagged", company_relevant=True,
            sentiment="neutral", event_type="earnings",
        ),
        dict(
            common, ticker="SPCX", news_id=2, headline="General market news",
            status="skipped_no_explicit_match", company_relevant=None,
            sentiment=None, event_type=None,
        ),
    ]


def metrics(app):
    return {item.label: item.value for item in app.metric}


def test_skipped_records_are_not_neutral(run_page):
    app, client = run_page(sample_rows())
    assert not app.exception
    values = metrics(app)
    assert values["Processed records"] == "2"
    assert values["Relevant sentiment labels"] == "1"
    assert values["Skipped"] == "1"
    assert values["Neutral"] == "1"
    assert len(app.dataframe[0].value) == 1
    assert app.dataframe[0].value.iloc[0]["ticker"] == "ORCL"

    config = client.query.call_args.kwargs["job_config"]
    assert config.maximum_bytes_billed == 1_000_000_000
    assert {p.name for p in config.query_parameters} == {
        "start_date", "end_date"
    }


def test_company_filter_with_only_skipped_records(run_page):
    app, _ = run_page(sample_rows())
    app.multiselect[0].select("SPCX").run()
    assert not app.exception
    values = metrics(app)
    assert values["Processed records"] == "1"
    assert values["Relevant sentiment labels"] == "0"
    assert values["Skipped"] == "1"
    assert values["Neutral"] == "0"
    assert any("No relevant news" in item.value for item in app.info)


def test_irrelevant_tagged_news_is_excluded(run_page):
    rows = sample_rows()[:1]
    rows[0].update(company_relevant=False, sentiment="negative")
    app, _ = run_page(rows)
    assert not app.exception
    assert metrics(app)["Relevant sentiment labels"] == "0"
    assert metrics(app)["Negative"] == "0"


def test_empty_results_are_explicit(run_page):
    app, _ = run_page([])
    assert not app.exception
    assert any("No processed news records" in item.value for item in app.info)


def test_query_failure_has_no_dummy_fallback(run_page):
    app, _ = run_page(fail=True)
    assert not app.exception
    assert any("No dummy data is substituted" in item.value for item in app.error)
    assert not app.metric
