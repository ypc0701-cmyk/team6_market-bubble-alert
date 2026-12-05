# Headline eval: Gemini tags vs human labels

Generated 2026-12-05 19:37 UTC. Tagger: Lane 2 production tagger, model `gemini-3.5-flash-lite`.
Items scored: 50 (skipped by the name pre-filter, counted as not relevant: 10).
Human labels: one labeler for all items; 33 of 50 judged relevant.

| Field | Agreement (all) | Cohen's kappa | Agreement where both say relevant |
|---|---|---|---|
| Company relevant | 88% | 0.72 | n/a |
| Event type | 76% | 0.70 | 81% (n=31) |
| Sentiment | 76% | 0.68 | 81% (n=31) |

Relevance: precision 89%, recall 94% (TP 31, FP 4, FN 2, TN 13).

## Disagreements

| Ticker | Headline | Human (relevant, event, sentiment) | System | Status |
|---|---|---|---|---|
| GOOGL | Waymo’s robotaxis are headed to Canada | True, product_launch, positive | False, not_relevant, not_applicable | skipped_no_explicit_match |
| AVGO | Nvidia, Broadcom, and AMD roar higher as chip stocks rebound from worst week since 2001 | False, not_relevant, not_applicable | True, market_movement, positive | tagged |
| CIFR | Is It Worth Investing in Cipher Digital Inc. (CIFR) Based on Wall Street's Bullish Views? | True, other, neutral | True, market_movement, neutral | tagged |
| SOUN | SoundHound AI (SOUN) Could Be 31% Undervalued On LivePerson Deal Narrative | True, other, positive | True, acquisition, positive | tagged |
| AI | Why C3.ai Stock Is Down Today | True, market_movement, negative | True, other, negative | tagged |
| BBAI | BigBear.ai vs. Innodata: Which Technology Stock Is a Better Buy in 2026? | True, other, negative | True, other, neutral | tagged |
| AVGO | Broadcom Is Up More Than 25X in 10 Years. Can AI Drive the Next Chapter? | True, other, positive | True, other, neutral | tagged |
| APLD | Applied Digital (APLD) Reports Q3: Everything You Need To Know Ahead Of Earnings | True, other, neutral | True, earnings, neutral | tagged |
| NVDA | Why I Am Aggressively Loading the Truck on Nvidia on Repeat | True, other, positive | False, not_relevant, not_applicable | tagged |
| META | Meta Plans $65 Million Midterm Push on AI | True, regulation, neutral | True, other, neutral | tagged |
| APLD | GOOGL, MSFT AI Capex Worries Hammer Neocloud Stocks: CRWV, NBIS, IREN, APLD Give Up Best Week in Over 2 Months | False, not_relevant, not_applicable | True, market_movement, negative | tagged |
| GOOGL | Ex-Google CEO Eric Schmidt Says AI Could Eliminate 20% of Jobs at Large Companies | False, not_relevant, not_applicable | True, other, neutral | tagged |
| IREN | Cipher Digital Slips 3% Despite 20-year Barber Lake Lease Extension; TeraWulf Retreats 2%, IREN Limited Treads Water | False, not_relevant, not_applicable | True, market_movement, neutral | tagged |
| WULF | TeraWulf Intends To Commence $800M Common Stock Offering | True, financing, negative | True, financing, neutral | tagged |
| AMZN | Temu challenges Amazon for cross-border e-commerce dominance | True, other, negative | True, other, neutral | tagged |
| NBIS | Is Nebius Group (NBIS) A Bargain After Its Upsized Convertible Bond Offering? | True, financing, negative | True, financing, neutral | tagged |
| MSFT | Microsoft debuts in-house MAI-Thinking-1 model | True, product_launch, neutral | True, product_launch, positive | tagged |
| NBIS | CoreWeave vs Nebius: valuation, balance sheet, and catalysts compared | True, other, neutral | True, earnings, neutral | tagged |
