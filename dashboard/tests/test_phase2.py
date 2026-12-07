from pathlib import Path

import pandas as pd

from streamlit.testing.v1 import AppTest

PAGE = Path(__file__).resolve().parents[1] / "pages" / "2_Phase_2_Risk.py"


def test_preview_handles_missing_scores_and_honest_model_card():
    app = AppTest.from_file(str(PAGE)).run(timeout=30)
    assert not app.exception
    assert "DUMMY DATA" in app.warning[0].value
    assert any("SPCX" in item.value for item in app.info)
    assert any("does not establish" in item.value for item in app.info)
    scores = pd.read_csv(
        PAGE.parents[1] / "fixtures" / "phase2" / "model_scores.csv"
    )
    selected_week = app.selectbox[0].value
    trained_at = pd.to_datetime(
        scores.loc[scores.as_of.eq(selected_week), "trained_at"].iloc[0],
        utc=True,
    )
    expected = f"Last trained: **{trained_at:%Y-%m-%d %H:%M UTC}**"
    assert any(item.value == expected for item in app.markdown)
    assert not any(
        "trained_at is not yet provided" in item.value
        for item in app.markdown
    )
    assert len(app.dataframe[0].value) == 10
    assert any(item.value == "2 · DIVERGENCE" for item in app.metric)
    assert "Comparison" in app.dataframe[0].value.columns


def test_first_week_change_is_unavailable_not_zero():
    app = AppTest.from_file(str(PAGE)).run(timeout=30)
    app.selectbox[0].select("2026-11-06").run()
    assert not app.exception
    assert app.dataframe[0].value["Weekly change"].str.contains("first scored week").all()
    assert any("No dial reading" in item.value for item in app.info)
    assert not any(item.label == "Official dial" for item in app.metric)


def _check_distinct_model_versions(monkeypatch, served_model):
    import streamlit as st

    original_read_csv = pd.read_csv

    def read_csv(path, *args, **kwargs):
        frame = original_read_csv(path, *args, **kwargs)
        name = Path(path).name
        if name == "model_scores.csv":
            frame["model_name"] = served_model
            frame["model_version"] = served_model + "-test-version"
        elif name == "model_evaluation.csv":
            frame["model_version"] = (
                frame["model_name"] + "-test-version"
            )
        return frame

    st.cache_data.clear()
    monkeypatch.setattr(pd, "read_csv", read_csv)
    try:
        app = AppTest.from_file(str(PAGE)).run(timeout=30)
        assert not app.exception
        comparison = app.dataframe[1].value
        assert set(comparison.index) == {
            "baseline_drawdown", "baseline_vol",
            "logistic", "boosted_trees",
        }
        if served_model == "baseline_vol":
            assert any(
                "served model is the volatility baseline" in item.value
                for item in app.info
            )
    finally:
        st.cache_data.clear()


def test_comparison_keeps_models_with_distinct_versions(monkeypatch):
    _check_distinct_model_versions(monkeypatch, "logistic")


def test_served_baseline_has_explicit_message(monkeypatch):
    _check_distinct_model_versions(monkeypatch, "baseline_vol")
