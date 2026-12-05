"""Phase 3 headline eval: Gemini news tags vs human labels on 50 (ticker, headline) pairs.

Two steps, so the human labels stay blind:

  1. tag    - runs Lane 2's production tagger (training/news_tagging_batch.tag_headlines:
              the same name pre-filter, prompt, model and schema) on the eval items and
              writes Gemini's answers to a CSV. Nothing is printed, so labeling can
              continue without seeing the model's answers.
  2. score  - only after every human label is in: compares the two and writes a report.

Input: the eval sheet downloaded as CSV (File > Download > Comma-separated values).
Needed columns: news_id, ticker, human_company_relevant, human_event_type, human_sentiment.

Scoring rules (decided before seeing results):
  - An item the pre-filter skips never reaches Gemini; it counts as the system's answer
    "not relevant / not_relevant / not_applicable", because that is what production does.
  - Relevance: accuracy, precision and recall for "relevant", and Cohen's kappa.
  - Event type and sentiment: agreement and kappa on all items (an irrelevant item must be
    not_relevant / not_applicable on both sides), and agreement on items both sides call relevant.
  - One human labeler (Javier) labeled all items, so this measures agreement with one person's
    judgment; there is no human-vs-human agreement to compare against.

Run from the repo root in Cloud Shell:
    python evaluation/headline_eval.py tag   --sheet eval_sheet.csv
    python evaluation/headline_eval.py score --sheet eval_sheet.csv
"""
import argparse
import csv
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "training"))

PROJECT = "market-bubble-alert"
OUT_DIR = os.path.join(ROOT, "evaluation", "output")
GEMINI_CSV = os.path.join(OUT_DIR, "headline_eval_gemini.csv")
REPORT_MD = os.path.join(OUT_DIR, "headline_eval_report.md")

NOT_REL = ("not_relevant", "not_applicable")

NEWS_SQL = f"""
SELECT news_id, UPPER(ticker) AS ticker, ANY_VALUE(headline) AS headline,
       ANY_VALUE(summary) AS summary, ANY_VALUE(published_date) AS published_date
FROM `{PROJECT}.raw.news_items`
WHERE news_id IN UNNEST(@ids)
GROUP BY news_id, UPPER(ticker)
"""

NAMES_SQL = f"""
SELECT UPPER(ticker) AS ticker, ANY_VALUE(company_name) AS company_name
FROM (
  SELECT ticker, company_name FROM `{PROJECT}.marts.universe_members`
  UNION ALL
  SELECT ticker, company_name FROM `{PROJECT}.marts.basket_members`
)
GROUP BY 1
"""


# ----------------------------------------------------------------------------- io


def read_sheet(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    need = {"news_id", "ticker"}
    if not rows or not need <= set(rows[0]):
        raise SystemExit(f"{path}: needs columns {sorted(need)}; found {sorted(rows[0]) if rows else 'no rows'}")
    for r in rows:
        r["news_id"] = int(float(r["news_id"]))
        r["ticker"] = r["ticker"].strip().upper()
    return rows


def norm_bool(v):
    v = str(v).strip().lower()
    if v in ("true", "t", "yes", "1"):
        return True
    if v in ("false", "f", "no", "0"):
        return False
    return None


def norm_label(v):
    return str(v or "").strip().lower().replace(" ", "_")


# ---------------------------------------------------------------------------- tag


def cmd_tag(a):
    from google import genai
    from google.cloud import bigquery

    from news_tagging_batch import tag_headlines

    items = read_sheet(a.sheet)
    bq = bigquery.Client(project=PROJECT)
    cfg = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ArrayQueryParameter("ids", "INT64", sorted({r["news_id"] for r in items}))])
    news = {(r["news_id"], r["ticker"]): dict(r) for r in bq.query(NEWS_SQL, job_config=cfg).result()}
    names = {r["ticker"]: r["company_name"] for r in bq.query(NAMES_SQL).result()}

    records, missing = [], []
    for it in items:
        n = news.get((it["news_id"], it["ticker"]))
        if n is None:
            missing.append(f"{it['ticker']}/{it['news_id']}")
            continue
        records.append(n)
    if missing:
        raise SystemExit(f"Not found in raw.news_items: {missing}")

    client = genai.Client(vertexai=True, project=PROJECT, location="global")
    results, stats = tag_headlines(client, records, names)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(GEMINI_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["news_id", "ticker", "status", "prefilter_decision", "match_source",
                    "company_relevant", "event_type", "sentiment", "confidence", "explanation", "error"])
        for rec, res in zip(records, results):
            t = res.tag
            w.writerow([rec["news_id"], res.ticker, res.status, res.prefilter_decision, res.match_source,
                        t.company_relevant if t else "", t.event_type.value if t else "",
                        t.sentiment.value if t else "", t.confidence if t else "",
                        t.explanation if t else "", res.error or ""])
    # Counts only: no answers, so labeling stays blind.
    print(f"Tagged {len(records)} items -> {GEMINI_CSV}")
    print("Counts:", json.dumps(stats))
    if stats.get("errors"):
        print("Some items errored; rerun `tag` to retry them before scoring.")


# -------------------------------------------------------------------------- score


def kappa(pairs):
    """Cohen's kappa for a list of (a, b) labels."""
    n = len(pairs)
    if n == 0:
        return None
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return None if pe == 1 else (po - pe) / (1 - pe)


def system_answer(g):
    """Gemini's row -> (relevant, event, sentiment) as the production system would answer."""
    if g["status"] == "skipped_no_explicit_match":
        return False, *NOT_REL
    if g["status"] != "tagged":
        return None, None, None
    rel = norm_bool(g["company_relevant"])
    return rel, norm_label(g["event_type"]), norm_label(g["sentiment"])


def score(items, gemini):
    rows, problems = [], []
    for it in items:
        key = (it["news_id"], it["ticker"])
        h_rel = norm_bool(it.get("human_company_relevant"))
        h_evt, h_sen = norm_label(it.get("human_event_type")), norm_label(it.get("human_sentiment"))
        if h_rel is None or not h_evt or not h_sen:
            problems.append(f"unlabeled: {key}")
            continue
        g = gemini.get(key)
        if g is None:
            problems.append(f"no Gemini row: {key}")
            continue
        s_rel, s_evt, s_sen = system_answer(g)
        if s_rel is None:
            problems.append(f"Gemini error: {key}")
            continue
        rows.append(dict(key=key, headline=it.get("headline", ""), status=g["status"],
                         h=(h_rel, h_evt, h_sen), s=(s_rel, s_evt, s_sen)))

    n = len(rows)
    tp = sum(r["h"][0] and r["s"][0] for r in rows)
    fp = sum((not r["h"][0]) and r["s"][0] for r in rows)
    fn = sum(r["h"][0] and (not r["s"][0]) for r in rows)
    both_rel = [r for r in rows if r["h"][0] and r["s"][0]]

    def agree(rs, i):
        return (sum(r["h"][i] == r["s"][i] for r in rs) / len(rs)) if rs else None

    return {
        "n_scored": n,
        "problems": problems,
        "skipped_by_prefilter": sum(r["status"] == "skipped_no_explicit_match" for r in rows),
        "human_relevant": sum(r["h"][0] for r in rows),
        "relevance": {
            "accuracy": agree(rows, 0),
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "kappa": kappa([(r["h"][0], r["s"][0]) for r in rows]),
            "tp": tp, "fp": fp, "fn": fn, "tn": n - tp - fp - fn,
        },
        "event_type": {"agreement_all": agree(rows, 1), "kappa_all": kappa([(r["h"][1], r["s"][1]) for r in rows]),
                       "agreement_both_relevant": agree(both_rel, 1), "n_both_relevant": len(both_rel)},
        "sentiment": {"agreement_all": agree(rows, 2), "kappa_all": kappa([(r["h"][2], r["s"][2]) for r in rows]),
                      "agreement_both_relevant": agree(both_rel, 2), "n_both_relevant": len(both_rel)},
        "disagreements": [
            {"ticker": r["key"][1], "news_id": r["key"][0], "headline": r["headline"][:120],
             "human": r["h"], "system": r["s"], "status": r["status"]}
            for r in rows if r["h"] != r["s"]
        ],
    }


def fmt(x, pct=True):
    if x is None:
        return "n/a"
    return f"{x:.0%}" if pct else f"{x:.2f}"


def report_md(res, model):
    rel, ev, se = res["relevance"], res["event_type"], res["sentiment"]
    lines = [
        "# Headline eval: Gemini tags vs human labels",
        "",
        f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}. Tagger: Lane 2 production tagger, model `{model}`.",
        f"Items scored: {res['n_scored']} (skipped by the name pre-filter, counted as not relevant: {res['skipped_by_prefilter']}).",
        f"Human labels: one labeler for all items; {res['human_relevant']} of {res['n_scored']} judged relevant.",
        "",
        "| Field | Agreement (all) | Cohen's kappa | Agreement where both say relevant |",
        "|---|---|---|---|",
        f"| Company relevant | {fmt(rel['accuracy'])} | {fmt(rel['kappa'], False)} | n/a |",
        f"| Event type | {fmt(ev['agreement_all'])} | {fmt(ev['kappa_all'], False)} | {fmt(ev['agreement_both_relevant'])} (n={ev['n_both_relevant']}) |",
        f"| Sentiment | {fmt(se['agreement_all'])} | {fmt(se['kappa_all'], False)} | {fmt(se['agreement_both_relevant'])} (n={se['n_both_relevant']}) |",
        "",
        f"Relevance: precision {fmt(rel['precision'])}, recall {fmt(rel['recall'])} "
        f"(TP {rel['tp']}, FP {rel['fp']}, FN {rel['fn']}, TN {rel['tn']}).",
        "",
        "## Disagreements",
        "",
        "| Ticker | Headline | Human (relevant, event, sentiment) | System | Status |",
        "|---|---|---|---|---|",
    ]
    for d in res["disagreements"]:
        h = ", ".join(str(x) for x in d["human"])
        s = ", ".join(str(x) for x in d["system"])
        lines.append(f"| {d['ticker']} | {d['headline'].replace('|', '/')} | {h} | {s} | {d['status']} |")
    if res["problems"]:
        lines += ["", "## Not scored", "", *[f"- {p}" for p in res["problems"]]]
    return "\n".join(lines) + "\n"


def cmd_score(a):
    from gemini_news_tagger import DEFAULT_MODEL

    items = read_sheet(a.sheet)
    if not os.path.exists(GEMINI_CSV):
        raise SystemExit(f"Run `tag` first: {GEMINI_CSV} not found")
    with open(GEMINI_CSV, newline="", encoding="utf-8") as f:
        gemini = {(int(r["news_id"]), r["ticker"].upper()): r for r in csv.DictReader(f)}
    res = score(items, gemini)
    unlabeled = [p for p in res["problems"] if p.startswith("unlabeled")]
    if unlabeled and not a.allow_partial:
        raise SystemExit(f"{len(unlabeled)} items are not labeled yet. Finish labeling first "
                         f"(or pass --allow-partial).")
    md = report_md(res, DEFAULT_MODEL)
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    print(f"Report written to {REPORT_MD}")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tag")
    t.add_argument("--sheet", required=True)
    s = sub.add_parser("score")
    s.add_argument("--sheet", required=True)
    s.add_argument("--allow-partial", action="store_true")
    a = p.parse_args()
    {"tag": cmd_tag, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    main()
