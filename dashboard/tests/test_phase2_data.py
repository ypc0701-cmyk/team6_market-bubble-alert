from pathlib import Path
import sys

import pandas as pd
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phase2_data import load_live, expected_members

FIXTURES = ROOT / 'fixtures' / 'phase2'


def warehouse(project, dataset, table):
    if table == 'basket_members':
        return pd.DataFrame([{'ticker': t, 'added_date': '2020-01-01', 'removed_date': None}
                             for t in ['CRWV', 'SPCX']])
    return pd.read_csv(FIXTURES / f'{table}.csv')


def api_payload():
    scores = warehouse('', '', 'model_scores')
    latest = scores.loc[scores.as_of.eq(scores.as_of.max()) & scores.role.eq('our_basket')]
    return {'data_source': 'bigquery', 'stocks': latest.to_dict('records')}


def test_missing_tables_do_not_become_dummy_scores():
    def missing(*args):
        raise RuntimeError('missing')
    data, notes, source = load_live('market-bubble-alert', query=missing)
    assert data['model_scores'].empty
    assert len(notes) == 4
    assert 'BigQuery' in source


def test_dummy_api_is_rejected_and_warehouse_retained():
    data, notes, source = load_live('market-bubble-alert', query=warehouse,
                                  fetch=lambda: {'data_source': 'dummy'})
    assert len(data['model_scores']) == 38
    assert 'BigQuery' in source
    assert any('still serving dummy' in n for n in notes)
    assert expected_members(data, '2026-11-13') == ['CRWV', 'SPCX']


def test_valid_api_is_used_for_latest_basket_only():
    data, notes, source = load_live('market-bubble-alert', query=warehouse, fetch=api_payload)
    assert 'API latest basket' in source
    assert len(data['model_scores']) == 38
    assert not notes


def test_stale_api_is_rejected():
    payload = api_payload()
    payload['stocks'][0]['as_of'] = '2026-11-06'
    data, notes, source = load_live('market-bubble-alert', query=warehouse, fetch=lambda: payload)
    assert source.startswith('BigQuery')
    assert any('date or population' in n for n in notes)


def test_api_failure_falls_back_to_warehouse():
    def fail():
        raise TimeoutError('timed out')
    data, notes, source = load_live('market-bubble-alert', query=warehouse, fetch=fail)
    assert not data['model_scores'].empty
    assert source.startswith('BigQuery')
    assert any('TimeoutError' in n for n in notes)


def test_live_page_missing_tables_stops_without_dummy_results(monkeypatch):
    import phase2_data
    monkeypatch.setenv('PHASE2_DATA_MODE', 'live')
    def missing(*args):
        raise RuntimeError('missing')
    monkeypatch.setattr(phase2_data, 'query_frame', missing)
    app = AppTest.from_file(str(ROOT / 'pages' / '2_Phase_2_Risk.py')).run(timeout=30)
    assert not app.exception
    assert any('Live scores are not ready' in e.value for e in app.error)
    assert not app.metric
    assert not any('DUMMY DATA' in w.value for w in app.warning)


def test_live_page_renders_warehouse_without_evaluation(monkeypatch):
    import phase2_data
    import streamlit as st
    st.cache_data.clear()
    monkeypatch.setenv('PHASE2_DATA_MODE', 'live')
    def partial(project, dataset, table):
        if table == 'model_evaluation':
            raise RuntimeError('not ready')
        return warehouse(project, dataset, table)
    monkeypatch.setattr(phase2_data, 'query_frame', partial)
    monkeypatch.setattr(phase2_data, 'fetch_basket', lambda: {'data_source': 'dummy'})
    app = AppTest.from_file(str(ROOT / 'pages' / '2_Phase_2_Risk.py')).run(timeout=30)
    assert not app.exception
    assert any('No matching test evaluation' in e.value for e in app.info)
    assert any('still serving dummy' in w.value for w in app.warning)
    assert len(app.metric) >= 3
    st.cache_data.clear()
