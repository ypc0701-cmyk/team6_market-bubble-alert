"""Unit tests for the brief's fact-check (no network). Run: python -m pytest brief/test_weekly_brief.py -q"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from weekly_brief import fact_check  # noqa: E402

FACTS = {
    "brief_date": "2026-12-04",
    "dial": {"level": 3, "label": "TOPPING", "speculative_median_drawdown": "-34.2%",
             "speculative_broken": "8 of 10", "sp500_distance_from_high": "-2.1%"},
    "model": {"riskiest_5": [{"ticker": "CIFR", "prob_drop_20pct_60d": "75%", "rank": "1 of 141"}],
              "test_period": {"auc": {"baseline_vol": "0.62"}}},
}


def test_numbers_from_facts_pass():
    text = "The dial is at Level 3 (TOPPING) on 2026-12-04. The median speculative name is 34.2% below its high; 8 of 10 are broken. CIFR ranks 1 of 141 at 75%."
    assert fact_check(text, FACTS) == []


def test_sign_is_ignored():
    assert fact_check("The S&P 500 is -2.1% from its high, down 2.1%.", FACTS) == []


def test_invented_percentage_fails():
    assert fact_check("Risk rose 12% this week.", FACTS) == ["12%"]


def test_invented_decimal_fails():
    assert fact_check("AUC of 0.71.", FACTS) == ["0.71"]


def test_small_counts_without_percent_are_free():
    assert fact_check("Three things to watch: 2 conditions and 5 names.", FACTS) == []


def test_large_invented_integer_fails():
    assert fact_check("Coverage grew to 158 stocks.", FACTS) == ["158"]


def test_ticker_digits_ignored():
    assert fact_check("C3.ai and S&P500 moved.", FACTS) == []


def test_trailing_zero_equivalence():
    assert fact_check("AUC 0.620", FACTS) == []


def test_style_check_flags_field_names():
    from weekly_brief import style_check
    assert style_check("The sp500 leg has 3.3 pts to fall and deterioration is true.") == ["is true", "leg", "sp500"]
    assert style_check("The S&P 500 needs a further 3.3 pts decline.") == []


def test_served_model_rule_follows_data():
    from weekly_brief import served_model_rule
    assert "volatility baseline" in served_model_rule("baseline_vol")
    assert "no ML model beat" in served_model_rule("baseline_drawdown")
    r = served_model_rule("logistic")
    assert "beat the simple baselines" in r and "no ML model" not in r


def test_style_check_catches_plural_legs():
    from weekly_brief import style_check
    assert style_check("the concentration ratio legs are already met") == ["legs"]
