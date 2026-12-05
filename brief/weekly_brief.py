"""Lane 3, Phase 3 part 5: the weekly "state of the bubble" brief.

Flow:
  1. facts   - SQL pulls every number the brief may use (dial, larger-basket dial,
               Phase 2 scores, evaluation) into one dictionary of display strings.
  2. write   - one Gemini call turns the facts into a structured brief (title,
               summary, sections). The prompt forbids numbers that are not in the facts.
  3. check   - every number in the brief must appear somewhere in the facts, and a
               style check rejects leaked field names. What the fact-check proves:
               no number was invented. What it does not prove: that each number is
               attached to the right company or has the right sign (signs are ignored).
               Sources are listed per brief (tables), not per claim.
  4. save    - only a brief that passed both checks is saved to marts.weekly_briefs,
               with its facts. If every attempt fails, nothing is saved and the script
               exits with an error, so a scheduled run shows as failed.

v1 uses the dial and the Phase 2 scores only. Headlines (part 3) and filing passages
(part 4) plug in through the `context` slots once those tables are live.

Run from Cloud Shell (uses your own Google credentials):
    python brief/weekly_brief.py --dry-run          # print facts + brief, write nothing
    python brief/weekly_brief.py                    # also save to marts.weekly_briefs
"""
import argparse
import json
import re
from datetime import date, datetime, timezone

from pydantic import BaseModel, Field

PROJECT = "market-bubble-alert"
DATASET = "marts"
TABLE = f"{PROJECT}.{DATASET}.weekly_briefs"
DEFAULT_MODEL = "gemini-3.5-flash"  # flash-lite tags well but writes stiffly
LOCATION = "global"
PROMPT_VERSION = "brief-v1.5"

# Integers up to this size may appear without being in the facts (counts such as
# "three names"), but never with a % sign. Everything else must match a fact.
FREE_SMALL_INT = 20

# --------------------------------------------------------------------------- SQL

DIAL_SQL = f"""
SELECT trade_date, dial_level, dial_label, dial_explanation, badge, is_armed, armed_since,
       divergence_run_days, is_held_today, breadth, spec_members_broken, spec_members_valid,
       spec_median_drawdown, mega_median_drawdown, spx_distance, concentration_distance,
       credit_status, cond_divergence, cond_deterioration, cond_repricing,
       quiet_days_used, armed_ceiling_date
FROM `{PROJECT}.{DATASET}.daily_signals`
WHERE trade_date <= @as_of
ORDER BY trade_date DESC
LIMIT 6
"""

LEVEL_SINCE_SQL = f"""
WITH cur AS (
  SELECT trade_date, dial_level FROM `{PROJECT}.{DATASET}.daily_signals`
  WHERE trade_date <= @as_of ORDER BY trade_date DESC LIMIT 1
),
last_other AS (
  SELECT MAX(d.trade_date) AS d FROM `{PROJECT}.{DATASET}.daily_signals` d, cur
  WHERE d.trade_date <= cur.trade_date AND d.dial_level != cur.dial_level
)
SELECT MIN(d.trade_date) AS level_since
FROM `{PROJECT}.{DATASET}.daily_signals` d, cur, last_other
WHERE d.trade_date <= cur.trade_date
  AND d.trade_date > IFNULL(last_other.d, DATE '1900-01-01')
"""

UNIVERSE_DIAL_SQL = f"""
SELECT trade_date, universe_dial_level, universe_dial_label, official_dial_level,
       univ_members_broken, univ_members_valid
FROM `{PROJECT}.{DATASET}.universe_dial_daily`
WHERE trade_date <= @as_of
ORDER BY trade_date DESC
LIMIT 1
"""

SCORES_SQL = f"""
WITH names AS (
  SELECT UPPER(ticker) AS ticker, ANY_VALUE(company_name) AS company_name
  FROM (
    SELECT ticker, company_name FROM `{PROJECT}.{DATASET}.universe_members`
    UNION ALL
    SELECT ticker, company_name FROM `{PROJECT}.{DATASET}.basket_members`
  )
  GROUP BY 1
),
week AS (
  SELECT MAX(as_of) AS as_of FROM `{PROJECT}.{DATASET}.model_scores` WHERE as_of <= @as_of
)
SELECT s.as_of, s.ticker, n.company_name, s.role, s.model_name, s.trained_at,
       s.prob_drop_20pct_60d, s.prob_change_1w, s.rank_in_universe, s.universe_size,
       s.pct_rank_in_universe
FROM `{PROJECT}.{DATASET}.model_scores` s
JOIN week USING (as_of)
LEFT JOIN names n ON n.ticker = UPPER(s.ticker)
"""

BASKET_SQL = f"""
SELECT UPPER(ticker) AS ticker, company_name
FROM `{PROJECT}.{DATASET}.basket_members`
WHERE basket = 'speculative'
  AND SAFE_CAST(CAST(added_date AS STRING) AS DATE) <= @as_of
  AND (SAFE_CAST(NULLIF(CAST(removed_date AS STRING), '') AS DATE) IS NULL
       OR SAFE_CAST(CAST(removed_date AS STRING) AS DATE) > @as_of)
"""

# Why a basket name has no score: the R5 screen in weekly_features (history, price, liquidity).
SCREEN_SQL = f"""
SELECT UPPER(ticker) AS ticker, days_listed, adj_close AS close, adv_20d_usd, is_screen_eligible, is_model_eligible
FROM `{PROJECT}.{DATASET}.weekly_features`
WHERE as_of = @as_of AND UPPER(ticker) IN UNNEST(@tickers)
"""


def unscored_reason(row):
    if row is None:
        return "listed too recently to have a weekly feature row (under 60 trading days)"
    if (row["days_listed"] or 0) < 126:
        return "fewer than 126 trading days of history"
    if row["close"] is not None and row["close"] <= 2:
        return "share price at or below the $2 screen"
    if row["adv_20d_usd"] is not None and row["adv_20d_usd"] < 5_000_000:
        return "trading volume below the $5M-a-day screen"
    return "incomplete feature data this week"


# One-line meanings, from docs/methodology.md section 3 (levels) and section 2 (conditions).
LEVEL_MEANINGS = {
    "0 CALM": "not armed, and no condition true",
    "1 STRAIN": "early signs without confirmation (divergence not yet held, credit at watch, or armed with nothing stronger true)",
    "2 DIVERGENCE": "armed (the junk-first breakdown is on record) while the S&P 500 is still within 5% of its high",
    "3 TOPPING": "armed, and the broad market has started to give way (at least one deterioration condition true)",
    "4 REPRICING": "armed, and the decline has reached the giants (repricing condition true)",
    "5 WASHOUT": "a full bear: S&P 500 at least 20% below its high, breadth at 90% or more, credit at stress",
}

EVAL_SQL = f"""
SELECT model_name, metric, value, ci_low, ci_high
FROM `{PROJECT}.{DATASET}.model_evaluation`
WHERE split = 'test' AND population IN ('universe') AND metric IN ('auc', 'base_rate')
QUALIFY evaluated_at = MAX(evaluated_at) OVER ()
"""

# ------------------------------------------------------------------ formatting


def pct(x, digits=1, signed=True):
    """0.1234 -> '+12.3%'. None -> 'n/a'."""
    if x is None:
        return "n/a"
    s = f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"
    return s


def pts(x, digits=1):
    """A change in probability, 0.034 -> '+3.4 pts'."""
    if x is None:
        return "n/a"
    if abs(x * 100) < 0.05:
        return "0.0 pts"
    return f"{x * 100:+.{digits}f} pts"


def num(x, digits=2):
    return "n/a" if x is None else f"{x:.{digits}f}"


def iso(d):
    return d.isoformat() if hasattr(d, "isoformat") else (str(d) if d is not None else None)


# ----------------------------------------------------------------------- facts


def query(bq, sql, as_of):
    from google.cloud import bigquery

    cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("as_of", "DATE", as_of)])
    return [dict(r) for r in bq.query(sql, job_config=cfg).result()]


def transitions(d):
    """Each neighbouring level's trigger, which legs are already met, and how far the rest are.
    Distances are computed here, in code, so the model never has to do arithmetic."""
    spx, mega, conc = d["spx_distance"], d["mega_median_drawdown"], d["concentration_distance"]
    breadth, credit = d["breadth"], d["credit_status"]

    def gap(value, threshold):  # percentage points still to fall before value <= threshold
        if value is None:
            return "n/a"
        g = (value - threshold) * 100
        return "already met" if g <= 0 else f"{g:.1f} pts further to fall"

    up4 = {
        "trigger": "Level 4 REPRICING: armed, S&P 500 at least 10% below its high, AND (megacap median at least 15% below its high OR concentration ratio at least 5% below its 126-day high)",
        "sp500_condition": gap(spx, -0.10),
        "megacap_condition": gap(mega, -0.15),
        "concentration_condition": gap(conc, -0.05),
    }
    up5 = {
        "trigger": "Level 5 WASHOUT: S&P 500 at least 20% below its high AND breadth at 90% or more AND credit at stress",
        "sp500_condition": gap(spx, -0.20),
        "breadth_condition": "already met" if breadth is not None and breadth >= 0.90 else "not met",
        "credit_condition": "already met" if credit == "stress" else f"not met (credit is {credit})",
    }
    down = {
        "trigger": "Level 3 needs at least one deterioration condition: S&P 500 at least 5% below its high, OR concentration ratio at least 5% below its 126-day high, OR credit at stress. If none holds while armed, the dial drops to Level 2 (S&P within 5% of its high) or Level 1.",
        "sp500_deterioration": "true" if spx is not None and spx <= -0.05 else "false",
        "concentration_deterioration": "true" if conc is not None and conc <= -0.05 else "false",
        "credit_deterioration": "true" if credit == "stress" else "false",
    }
    disarm = {
        "rule": "armed ends after 18 quiet months (378 quiet trading days; the clock is paused at Level 3 and above) or at the 36-month ceiling, whichever comes first",
        "quiet_days_used": d["quiet_days_used"],
        "ceiling_date": iso(d["armed_ceiling_date"]),
    }
    return {"up_to_level_4": up4, "up_to_level_5": up5, "down_from_level_3": down, "disarming": disarm}


def headline_fact(d, t):
    """The single most decision-relevant sentence, written in code so the model only has to use it."""
    lvl = d["dial_level"]
    if lvl == 3:
        up = t["up_to_level_4"]
        legs_met = [k for k in ("megacap_condition", "concentration_condition") if up[k] == "already met"]
        if up["sp500_condition"] != "already met" and legs_met:
            return (f"The dial is one step from Level 4 REPRICING: the other conditions are already met, and the "
                    f"S&P 500 needs {up['sp500_condition'].replace(' further to fall', '')} further decline to trigger it.")
    return f"The dial is at Level {lvl} {d['dial_label']}."


SERVED_PLAIN = {
    "baseline_vol": "the volatility baseline (the score is mostly a stock's own recent volatility)",
    "baseline_drawdown": "the drawdown baseline (the score is mostly how far a stock sits below its high)",
    "logistic": "the logistic regression model",
    "boosted_trees": "the boosted trees model",
}


def served_model_rule(served):
    plain = SERVED_PLAIN.get(served, served)
    if served.startswith("baseline_"):
        return f"no ML model beat the simple baselines on the pre-registered test, so {plain} is served"
    return f"{plain} beat the simple baselines on the pre-registered test and is served"


def build_facts(bq, as_of):
    """Every number the brief may use, as display strings, plus their source tables."""
    dial_rows = query(bq, DIAL_SQL, as_of)
    if not dial_rows:
        raise SystemExit(f"No daily_signals rows on or before {as_of}")
    d, week_ago = dial_rows[0], dial_rows[-1]
    since = query(bq, LEVEL_SINCE_SQL, as_of)[0]["level_since"]

    facts = {
        "brief_date": iso(d["trade_date"]),
        "dial": {
            "level": d["dial_level"],
            "label": d["dial_label"],
            "level_since": iso(since),
            "level_one_week_earlier": week_ago["dial_level"],
            "label_one_week_earlier": week_ago["dial_label"],
            "one_week_earlier_date": iso(week_ago["trade_date"]),
            "explanation": d["dial_explanation"],
            "badge": d["badge"],
            "is_armed": bool(d["is_armed"]),
            "armed_since": iso(d["armed_since"]),
            "divergence_run_days": d["divergence_run_days"],
            "speculative_broken": f"{d['spec_members_broken']} of {d['spec_members_valid']}",
            "breadth": pct(d["breadth"], 0, signed=False),
            "speculative_median_drawdown": pct(d["spec_median_drawdown"]),
            "megacap_median_drawdown": pct(d["mega_median_drawdown"]),
            "sp500_distance_from_high": pct(d["spx_distance"]),
            "concentration_distance_from_high": pct(d["concentration_distance"]),
            "credit_status": d["credit_status"],
            "conditions_today": {
                "divergence": bool(d["cond_divergence"]),
                "deterioration": bool(d["cond_deterioration"]),
                "repricing": bool(d["cond_repricing"]),
            },
        },
        "sources": ["marts.daily_signals"],
    }
    facts["dial"]["level_meanings"] = LEVEL_MEANINGS
    facts["dial"]["what_would_move_it"] = transitions(d)
    facts["headline_fact"] = headline_fact(d, facts["dial"]["what_would_move_it"])

    try:
        u = query(bq, UNIVERSE_DIAL_SQL, as_of)
    except Exception as e:  # table may not exist yet in an environment
        print(f"WARN universe_dial_daily unavailable: {e}")
        u = []
    if u:
        u = u[0]
        facts["larger_basket_dial"] = {
            "date": iso(u["trade_date"]),
            "level": u["universe_dial_level"],
            "label": u["universe_dial_label"],
            "agrees_with_official": u["universe_dial_level"] == u["official_dial_level"],
            "broken": f"{u['univ_members_broken']} of {u['univ_members_valid']}",
        }
        facts["sources"].append("marts.universe_dial_daily")

    rows = query(bq, SCORES_SQL, as_of)
    if rows:
        uni = sorted([r for r in rows if r["role"] == "universe"], key=lambda r: r["rank_in_universe"])
        ours = sorted([r for r in rows if r["role"] == "our_basket"], key=lambda r: r["pct_rank_in_universe"] or 9)
        moved = [r for r in uni if r["prob_change_1w"] is not None]

        def card(r):
            return {
                "ticker": r["ticker"],
                "company": r["company_name"] or r["ticker"],
                "prob_drop_20pct_60d": pct(r["prob_drop_20pct_60d"], 0, signed=False),
                "change_vs_last_week": pts(r["prob_change_1w"]),
                "rank": f"{r['rank_in_universe']} of {r['universe_size']}",
            }

        expected = query(bq, BASKET_SQL, as_of)
        scored = {r["ticker"].upper() for r in ours}
        missing_t = [b for b in expected if b["ticker"] not in scored]
        screen = {}
        if missing_t:
            from google.cloud import bigquery
            cfg = bigquery.QueryJobConfig(query_parameters=[
                bigquery.ScalarQueryParameter("as_of", "DATE", rows[0]["as_of"]),
                bigquery.ArrayQueryParameter("tickers", "STRING", [b["ticker"] for b in missing_t])])
            screen = {r["ticker"]: dict(r) for r in bq.query(SCREEN_SQL, job_config=cfg).result()}
        missing = [{"name": f"{b['company_name']} ({b['ticker']})", "reason": unscored_reason(screen.get(b["ticker"]))}
                   for b in missing_t]
        basket_moves = [r for r in ours if r["prob_change_1w"] is not None]

        first = rows[0]
        facts["model"] = {
            "scores_week": iso(first["as_of"]),
            "served_model": first["model_name"],
            "trained_at": iso(first["trained_at"].date()) if first["trained_at"] else None,
            "universe_size": uni[0]["universe_size"] if uni else None,
            "what_the_score_means": "estimated probability that the stock falls 20% or more within 60 trading days",
            "riskiest_5": [card(r) for r in uni[:5]],
            "biggest_risers": [card(r) for r in sorted(moved, key=lambda r: -r["prob_change_1w"])[:3]],
            "biggest_fallers": [card(r) for r in sorted(moved, key=lambda r: r["prob_change_1w"])[:3]],
            "our_basket": [
                {**card(r), "riskiest_share_of_universe": pct(r["pct_rank_in_universe"], 0, signed=False)}
                for r in ours
            ],
            "our_basket_scored": f"{len(ours)} of {len(expected)}",
            "our_basket_not_scored": missing,
            "our_basket_not_scored_note": "screen rule: 126 trading days of history, share price above $2, $5M average daily trading",
            "our_basket_in_riskiest_10pct": f"{sum(1 for r in ours if (r['pct_rank_in_universe'] or 1) <= 0.10)} of {len(ours)} scored",
            "our_basket_biggest_mover": card(max(basket_moves, key=lambda r: abs(r["prob_change_1w"]))) if basket_moves else None,
            "our_basket_big_moves_must_mention": [card(r) for r in basket_moves if abs(r["prob_change_1w"]) >= 0.10],
        }
        facts["sources"].append("marts.model_scores")

    try:
        ev = query(bq, EVAL_SQL, as_of)
    except Exception as e:
        print(f"WARN model_evaluation unavailable: {e}")
        ev = []
    if ev and "model" in facts:
        auc = {r["model_name"]: r for r in ev if r["metric"] == "auc"}
        base = next((r["value"] for r in ev if r["metric"] == "base_rate"), None)
        facts["model"]["test_period"] = {
            "auc": {m: num(r["value"]) for m, r in sorted(auc.items())},
            "base_rate": pct(base, 0, signed=False) if base is not None else "n/a",
            "rule": served_model_rule(facts["model"]["served_model"]),
        }
        facts["sources"].append("marts.model_evaluation")

    return facts


# ------------------------------------------------------------------------ brief


class Brief(BaseModel):
    title: str = Field(description="One line, at most 12 words, stating this week's reading.")
    summary: str = Field(description="Two or three plain sentences: where the dial stands, whether it moved, what it means.")
    dial: str = Field(description="One short paragraph explaining the dial reading and the conditions behind it.")
    stocks: str = Field(description="One short paragraph on the riskiest names and the biggest weekly moves in model risk.")
    our_basket: str = Field(description="One or two sentences on how our 11 speculative names rank against the wider AI universe.")
    watch: list[str] = Field(description="Two or three bullet points: what would move the dial up or down next.")
    caveat: str = Field(description="One sentence on the limits of this system (not investment advice, model limits).")


INSTRUCTIONS = """You write a one-page weekly brief on the state of the AI stock bubble for a smart reader who is not a specialist.
Explain what the readings mean in plain words; do not list raw field names or true/false flags.
The summary must open with headline_fact (you may reword it, keeping its numbers).
Never write field names, underscores, or words like true/false; say "the S&P 500", "the largest tech companies", "credit markets".
Name companies by their short name (Nvidia, not NVIDIA Corporation).
Every company in our_basket_big_moves_must_mention must be named, with its change, in the our_basket section.
In our_basket, say how many of our scored names are in the riskiest 10% of the universe (our_basket_in_riskiest_10pct).
For "watch", use the what_would_move_it facts in plain words: which parts of the next trigger are already met and how far the rest are.
If some of our basket is not scored, say how many are scored, which are missing, and the reason given for each.
Describe declines in words ("6.7% below its high"), not with minus signs, and changes as "up 10.0 points".
"Armed" describes the system, never the market or the bubble: write "the system has been armed since <date>",
meaning the junk-first breakdown is on record. Write levels as "Level 3 TOPPING".
In the caveat, state which model is served and why, using the test_period rule, and that this is not investment advice.
Rules, all mandatory:
- Use ONLY the facts in the JSON below. Do not use outside knowledge, news, or opinions.
- Every number you write must appear in the facts exactly as written there (same digits, same % sign).
  Do not compute new numbers (no sums, differences or averages). Write dates as YYYY-MM-DD.
- The dial has six levels: 0 CALM, 1 STRAIN, 2 DIVERGENCE, 3 TOPPING, 4 REPRICING, 5 WASHOUT.
  Name the level and label exactly as given.
- The model score is an estimated probability that a stock falls 20% or more within 60 trading days.
  It is a risk ranking, not a forecast of returns.
- Plain, direct sentences. No hype, no advice to buy or sell.
"""


def render_prompt(facts, context=None):
    parts = [INSTRUCTIONS, "FACTS (JSON):", json.dumps(facts, indent=1, ensure_ascii=False)]
    if context:  # v2: tagged headlines and filing passages
        parts += ["CONTEXT (quote only, numbers inside it are not facts):", context]
    return "\n".join(parts)


def write_brief(facts, model=DEFAULT_MODEL, context=None):
    from google import genai
    from google.genai import types

    client = genai.Client(vertexai=True, project=PROJECT, location=LOCATION)
    resp = client.models.generate_content(
        model=model,
        contents=render_prompt(facts, context),
        config=types.GenerateContentConfig(
            temperature=0.2,
            response_mime_type="application/json",
            response_schema=Brief,
        ),
    )
    return resp.parsed if isinstance(resp.parsed, Brief) else Brief.model_validate_json(resp.text)


# ----------------------------------------------------------------- fact-check

NUM_RE = re.compile(r"(?<![A-Za-z0-9.])[-+−]?\d[\d,]*(?:\.\d+)?%?")
NAME_TERMS_RE = re.compile(r"S&P\s?500|Nasdaq[- ]?100|Russell\s?2000|Dow\s?30|10-[KQ]|20-F|40-F", re.I)


def _norm(tok):
    """'+12.3%' -> ('12.3', True); '2,026' -> ('2026', False). Sign is ignored: 'fell 12.3%' and '-12.3%' match."""
    t = tok.replace("−", "-").replace(",", "").lstrip("+-")
    is_pct = t.endswith("%")
    t = t.rstrip("%")
    if "." in t:
        t = t.rstrip("0").rstrip(".") or "0"
    t = t.lstrip("0") or "0"
    return t, is_pct


def allowed_numbers(facts):
    """Every number written anywhere in the facts, plus the parts of every date."""
    text = json.dumps(facts, ensure_ascii=False)
    allowed = {_norm(m) for m in NUM_RE.findall(text)}
    for y, mth, dd in re.findall(r"(\d{4})-(\d{2})-(\d{2})", text):
        for p in (y, mth, dd):
            allowed.add(_norm(p))
    # a number may be cited with or without its % sign only if the facts have it as a plain number too
    return allowed


def brief_text(b):
    return "\n".join([b.title, b.summary, b.dial, b.stocks, b.our_basket, *b.watch, b.caveat])


def fact_check(brief_or_text, facts):
    """Returns the list of numbers in the brief that are not in the facts (empty list = pass)."""
    text = brief_or_text if isinstance(brief_or_text, str) else brief_text(brief_or_text)
    text = NAME_TERMS_RE.sub(" ", text)  # names with digits are not numbers
    allowed = allowed_numbers(facts)
    bad = []
    for tok in NUM_RE.findall(text):
        n, is_pct = _norm(tok)
        if (n, is_pct) in allowed:
            continue
        if not is_pct and "." not in n and int(n) <= FREE_SMALL_INT:
            continue
        bad.append(tok)
    return bad


STYLE_RE = re.compile(r"_|\b(is|are) (true|false)\b|\bsp500\b|\blegs?\b|\bbaseline_vol\b", re.I)


def style_check(brief_or_text):
    """Returns leaked field names / raw flags (empty list = pass)."""
    text = brief_or_text if isinstance(brief_or_text, str) else brief_text(brief_or_text)
    return sorted({m.group(0) for m in STYLE_RE.finditer(text)})


def to_markdown(b, facts):
    lines = [f"# {b.title}", "", f"*Week of {facts['brief_date']}*", "", b.summary, "",
             "## The dial", b.dial, "", "## Stocks to watch", b.stocks, "", "## Our 11", b.our_basket, "",
             "## What would move it", *[f"- {w}" for w in b.watch], "", f"*{b.caveat}*", "",
             "Sources: " + ", ".join(f"`{s}`" for s in facts["sources"])]
    return "\n".join(lines)


# ------------------------------------------------------------------------- save


def save(bq, facts, brief, md, model, problems, table=TABLE):
    from google.cloud import bigquery

    schema = [
        bigquery.SchemaField("brief_date", "DATE"),
        bigquery.SchemaField("generated_at", "TIMESTAMP"),
        bigquery.SchemaField("model", "STRING"),
        bigquery.SchemaField("prompt_version", "STRING"),
        bigquery.SchemaField("title", "STRING"),
        bigquery.SchemaField("brief_markdown", "STRING"),
        bigquery.SchemaField("brief_json", "STRING"),
        bigquery.SchemaField("facts_json", "STRING"),
        bigquery.SchemaField("fact_check_passed", "BOOL"),
        bigquery.SchemaField("fact_check_unmatched", "STRING", mode="REPEATED"),
    ]
    bq.create_table(bigquery.Table(table, schema=schema), exists_ok=True)
    row = {
        "brief_date": facts["brief_date"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "title": brief.title,
        "brief_markdown": md,
        "brief_json": brief.model_dump_json(),
        "facts_json": json.dumps(facts, ensure_ascii=False),
        "fact_check_passed": not problems,
        "fact_check_unmatched": problems,
    }
    # A load job, not streaming: streaming into a table created seconds ago can fail.
    job = bq.load_table_from_json([row], table, job_config=bigquery.LoadJobConfig(
        schema=schema, write_disposition="WRITE_APPEND"))
    job.result()
    print(f"Saved to {table} (brief_date {facts['brief_date']})")


# ------------------------------------------------------------------------- main


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--dry-run", action="store_true", help="print facts and brief, write nothing")
    p.add_argument("--table", default=TABLE)
    p.add_argument("--tries", type=int, default=3, help="regenerate this many times if the fact-check fails")
    a = p.parse_args()

    from google.cloud import bigquery

    bq = bigquery.Client(project=PROJECT)
    facts = build_facts(bq, a.as_of)
    print("FACTS\n" + json.dumps(facts, indent=1, ensure_ascii=False))

    for attempt in range(1, a.tries + 1):
        brief = write_brief(facts, a.model)
        problems = fact_check(brief, facts)
        style = style_check(brief)
        print(f"\nAttempt {attempt}: fact-check {'PASSED' if not problems else 'FAILED, unmatched: ' + ', '.join(problems)}"
              f"; style {'PASSED' if not style else 'FAILED: ' + ', '.join(style)}")
        if not problems and not style:
            break

    md = to_markdown(brief, facts)
    print("\n" + md)
    if problems or style:
        # Never save a failed brief: the dashboard shows the latest row.
        raise SystemExit(f"\nNOT SAVED: failed after {a.tries} attempts "
                         f"(unmatched numbers: {problems or 'none'}; style: {style or 'none'})")
    if a.dry_run:
        return
    save(bq, facts, brief, md, a.model, problems, a.table)


if __name__ == "__main__":
    main()
