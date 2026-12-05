# Headline eval: Gemini news tags vs human labels (Phase 3, Dec 5 2026)

**Question.** Can the Lane 2 news tagger be trusted to decide which headlines are about a company, what kind of event they describe, and their sentiment toward that company, so the weekly brief can use them?

## Method

- **Items:** 50 (ticker, headline) pairs from `raw.news_items`, past year, drawn with a fixed seed: 40 that name the company (what the tagger sees) and 10 that do not (to test relevance). At least 2 per name for all 18 companies; no repeated stories.
- **System under test:** the production tagger, unchanged: name pre-filter, then `gemini-3.5-flash-lite` with the Lane 2 prompt and schema (`training/news_tagging_batch.tag_headlines`). Items the pre-filter skips count as the system answering "not relevant", because that is what production does.
- **Human labels:** one labeler (Javier) for all 50, from headline + summary only (exactly what Gemini sees), before any Gemini output was seen.
- **Review:** after scoring, every label was rechecked against the written rules (below). 17 items changed: 4 relevance and 13 event-type labels. 4 of the 17 moved **away** from Gemini's answer (items on which the blind label had agreed with Gemini). Both results are reported; the blind one was set before seeing any model output.
- **Scoring:** agreement and Cohen's kappa per field; relevance precision and recall; event type and sentiment also on items both sides call relevant. `evaluation/headline_eval.py`.

## Results

| Field | Blind | After rule review | 95% range (review) |
|---|---|---|---|
| Company relevant | 92% (kappa 0.80) | 88% (kappa 0.72) | 76% to 94% |
| Event type | 66% (kappa 0.58) | 76% (kappa 0.70) | 63% to 86% |
| Sentiment | 80% (kappa 0.73) | 76% (kappa 0.68) | 63% to 86% |

Relevance after review: precision 89%, recall 94%. Ranges are Wilson 95% intervals on 50 items.

## Findings

1. **Relevance is reliable enough to filter headlines for the brief.** Remaining errors: Gemini treats a stock as relevant whenever the headline states its move, even inside a multi-company list, although its own prompt says a list mention is not enough (3 items); one clear miss ("Why I Am Aggressively Loading the Truck on Nvidia" tagged not relevant); one false positive (a former Google CEO's general view on AI).
2. **The name pre-filter misses subsidiaries.** "Waymo's robotaxis are headed to Canada" never reached Gemini. Fix: add subsidiaries and brands to the aliases (Waymo, YouTube, DeepMind for Alphabet; Azure for Microsoft).
3. **Event type mostly splits on analyst and valuation pieces**, where the human says "other" and Gemini picks market_movement, earnings or acquisition. The categories need an "analyst view / valuation" option.
4. **Sentiment leans neutral.** In 5 of 6 sentiment disagreements Gemini said neutral where the human saw a direction (two stock offerings, Temu vs Amazon, BigBear.ai, Broadcom). This follows the prompt ("neutral when impact is unclear") but understates bad news; the brief should describe headline sentiment as conservative.

## Limits

- 50 items and one labeler: intervals are wide and there is no human-vs-human agreement to compare against.
- The review happened after seeing disagreements; the rule set was fixed beforehand (the tagger prompt) and applied to all 50 rows, but the blind result is the one set before any model output.
- One model and prompt version (`gemini-3.5-flash-lite`, `news-v4`); results do not carry over to other versions.

## Rules used in the review

- **Relevant:** substantively about the company; a passing mention, ETF holding, or one name in a list is not relevant.
- **earnings:** reported results or guidance; previews, analyst opinions and valuation pieces are not earnings.
- **financing:** the company raising money (stock or bond offerings); investor trades are not financing.
- **leadership:** an executive change; an executive selling stock is not leadership.
- **acquisition / partnership:** announced or completed; talks and speculation are "other".
- **product_launch:** an explicitly new product, service or feature.
- **regulation:** government rules or actions affecting the company.
- **market_movement:** the stock's price move is the news.
- **Sentiment:** toward that company; neutral when unclear; not_applicable when not relevant.

## Files

`labels_reviewed.csv` (human labels after review), `gemini_tags.csv` (tagger output), `report_blind.md`, `report_reviewed.md`.
