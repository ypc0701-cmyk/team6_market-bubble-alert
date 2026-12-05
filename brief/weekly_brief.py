"""Lane 3, Phase 3 part 5: the weekly "state of the bubble" brief.

Flow:
  1. facts   - SQL pulls every number the brief may use (dial, larger-basket dial,
               Phase 2 scores, evaluation) into one dictionary of display strings.
  2. write   - one Gemini call turns the facts into a structured brief (title,
               summary, sections). The prompt forbids numbers that are not in the facts.
  3. check   - every number in the brief is matched against the facts. Any number
               that is not there rejects the brief (rule: numbers come from our
               tables, never from the model).
  4. save    - the brief, its facts and the check result go to marts.weekly_briefs.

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
DEFAULT_MODEL = "gemini-3.5-flash-lite"
LOCATION = "global"
PROMPT_VERSION = "brief-v1"

# Integers up to this size may appear without being in the facts (counts such as
# "three names"), but never with a % sign. Everything else must match a fact.
FREE_SMALL_INT = 20

# --------------------------------------------------------------------------- SQL

DIAL_SQL = f"""
SELECT trade_date, dial_level, dial_label, dial_explanation, badge, is_armed, armed_since,
       divergence_run_days, is_held_today, breadth, spec_members_broken, spec_members_valid,
       spec_median_drawdown, mega_median_drawdown, spx_distance, concentration_distance,
       credit_status, cond_divergence, cond_deterioration, cond_repricing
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


def num(x, digits=2):
    return "n/a" if x is None else f"{x:.{digits}f}"


def iso(d):
    return d.isoformat() if hasattr(d, "isoformat") else (str(d) if d is not None else None)


# ----------------------------------------------------------------------- facts


def query(bq, sql, as_of):
    from google.cloud import bigquery

    cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("as_of", "DATE", as_of)])
    return [dict(r) for r in bq.query(sql, job_config=cfg).result()]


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
                "change_vs_last_week": pct(r["prob_change_1w"], 0) if r["prob_change_1w"] is not None else "n/a",
                "rank": f"{r['rank_in_universe']} of {r['universe_size']}",
            }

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
            "rule": "no ML model beat the simple baselines on the pre-registered test, so the volatility baseline is served",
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


INSTRUCTIONS = """You write a one-page weekly brief on the state of the AI stock bubble for a business audience.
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
    p.add_argument("--tries", type=int, default=2, help="regenerate this many times if the fact-check fails")
    a = p.parse_args()

    from google.cloud import bigquery

    bq = bigquery.Client(project=PROJECT)
    facts = build_facts(bq, a.as_of)
    print("FACTS\n" + json.dumps(facts, indent=1, ensure_ascii=False))

    for attempt in range(1, a.tries + 1):
        brief = write_brief(facts, a.model)
        problems = fact_check(brief, facts)
        print(f"\nAttempt {attempt}: fact-check {'PASSED' if not problems else 'FAILED, unmatched: ' + ', '.join(problems)}")
        if not problems:
            break

    md = to_markdown(brief, facts)
    print("\n" + md)
    if a.dry_run:
        return
    if problems:
        print("\nNot saved as passed: the brief still has numbers that are not in the facts.")
    save(bq, facts, brief, md, a.model, problems, a.table)


if __name__ == "__main__":
    main()
