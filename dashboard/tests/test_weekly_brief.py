from pathlib import Path
from unittest.mock import Mock

import pytest
import streamlit as st
from google.cloud import bigquery
from streamlit.testing.v1 import AppTest

PAGE = Path(__file__).resolve().parents[1] / "pages" / "3_Weekly_Brief.py"


@pytest.fixture
def run_page(monkeypatch):
    def run(rows=None, fail=False):
        st.cache_data.clear()
        client = Mock()

        if fail:
            client.query.side_effect = RuntimeError("Warehouse unavailable")
        else:
            client.query.return_value.result.return_value = rows or []

        monkeypatch.setattr(
            bigquery, "Client", Mock(return_value=client)
        )
        app = AppTest.from_file(str(PAGE)).run(timeout=30)
        client.close.assert_called_once()
        return app, client

    yield run
    st.cache_data.clear()


def brief_row(**changes):
    row = {
        "brief_date": "2026-12-04",
        "generated_at": "2026-12-05T03:25:00+00:00",
        "title": "Weekly test brief",
        "brief_markdown": "# Weekly test brief\n\nThe dial is at Level 3.",
        "facts_json": '{"dial": {"level": 3}}',
        "model": "test-model",
        "prompt_version": "test-v1",
    }
    row.update(changes)
    return row


def test_renders_brief_and_uses_checked_latest_row(run_page):
    app, client = run_page([brief_row()])
    assert not app.exception
    assert any("The dial is at Level 3." in x.value for x in app.markdown)
    assert len(app.json) == 1

    sql = client.query.call_args.args[0]
    assert "WHERE fact_check_passed = TRUE" in sql
    assert "ORDER BY generated_at DESC" in sql
    assert "LIMIT 1" in sql
    config = client.query.call_args.kwargs["job_config"]
    assert config.maximum_bytes_billed == 1_000_000_000


def test_no_checked_brief_shows_empty_state(run_page):
    app, _ = run_page([])
    assert not app.exception
    assert any("No brief has passed" in x.value for x in app.info)


def test_query_failure_shows_error_without_dummy_content(run_page):
    app, _ = run_page(fail=True)
    assert not app.exception
    assert any("could not be loaded" in x.value for x in app.error)
    assert not any("The dial is at Level 3." in x.value for x in app.markdown)


def test_invalid_facts_keep_brief_visible(run_page):
    app, _ = run_page([brief_row(facts_json="invalid json")])
    assert not app.exception
    assert any("could not be parsed" in x.value for x in app.warning)
    assert any("The dial is at Level 3." in x.value for x in app.markdown)
