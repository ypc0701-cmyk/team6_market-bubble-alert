# Headline eval: Gemini tags vs human labels

Generated 2026-12-05 19:20 UTC. Tagger: Lane 2 production tagger, model `gemini-3.5-flash-lite`.
Items scored: 50 (skipped by the name pre-filter, counted as not relevant: 10).
Human labels: one labeler for all items; 37 of 50 judged relevant.

| Field | Agreement (all) | Cohen's kappa | Agreement where both say relevant |
|---|---|---|---|
| Company relevant | 92% | 0.80 | n/a |
| Event type | 66% | 0.58 | 62% (n=34) |
| Sentiment | 80% | 0.73 | 82% (n=34) |

Relevance: precision 97%, recall 92% (TP 34, FP 1, FN 3, TN 12).

## Disagreements

| Ticker | Headline | Human (relevant, event, sentiment) | System | Status |
|---|---|---|---|---|
| ORCL | Oracle Has More Resilience Amid AI Pressures, Says Analyst. Plus, CarMax, Rivian, and More Stocks. | True, earnings, positive | True, other, positive | tagged |
| GOOGL | Waymo’s robotaxis are headed to Canada | True, product_launch, positive | False, not_relevant, not_applicable | skipped_no_explicit_match |
| CIFR | Is It Worth Investing in Cipher Digital Inc. (CIFR) Based on Wall Street's Bullish Views? | True, earnings, neutral | True, market_movement, neutral | tagged |
| SOUN | SoundHound AI (SOUN) Could Be 31% Undervalued On LivePerson Deal Narrative | True, earnings, positive | True, acquisition, positive | tagged |
| NVDA | Nvidia Tightens the Screws on China's AI Access — Cloud Partners Worldwide Must Restrict Chinese Customers Under New Rev | True, regulation, neutral | True, other, neutral | tagged |
| AI | Why C3.ai Stock Is Down Today | True, market_movement, negative | True, other, negative | tagged |
| SOUN | SoundHound AI CEO Sells Thousands of Shares After 40% Stock Crash | True, leadership, negative | True, other, negative | tagged |
| BBAI | BigBear.ai vs. Innodata: Which Technology Stock Is a Better Buy in 2026? | True, earnings, negative | True, other, neutral | tagged |
| SPCX | Former Tesla President Says Roadster Demo Could Be a ‘Not-So-Hidden Attempt’ to Knit TSLA and SPCX Together: ‘Probably S | True, acquisition, neutral | True, other, neutral | tagged |
| AVGO | Broadcom Is Up More Than 25X in 10 Years. Can AI Drive the Next Chapter? | True, earnings, positive | True, other, neutral | tagged |
| GOOGL | Walmart, Target, Amazon, Nvidia, Micron and Alphabet are part of Zacks Earnings Preview | True, earnings, neutral | False, not_relevant, not_applicable | tagged |
| NVDA | Why I Am Aggressively Loading the Truck on Nvidia on Repeat | True, market_movement, positive | False, not_relevant, not_applicable | tagged |
| META | Meta Plans $65 Million Midterm Push on AI | True, regulation, neutral | True, other, neutral | tagged |
| IREN | Cipher Digital Slips 3% Despite 20-year Barber Lake Lease Extension; TeraWulf Retreats 2%, IREN Limited Treads Water | False, not_relevant, not_applicable | True, market_movement, neutral | tagged |
| WULF | TeraWulf Intends To Commence $800M Common Stock Offering | True, market_movement, negative | True, financing, neutral | tagged |
| AMZN | Temu challenges Amazon for cross-border e-commerce dominance | True, other, negative | True, other, neutral | tagged |
| NBIS | Is Nebius Group (NBIS) A Bargain After Its Upsized Convertible Bond Offering? | True, market_movement, negative | True, financing, neutral | tagged |
| MSFT | Microsoft debuts in-house MAI-Thinking-1 model | True, product_launch, neutral | True, product_launch, positive | tagged |
| NBIS | CoreWeave vs Nebius: valuation, balance sheet, and catalysts compared | True, market_movement, neutral | True, earnings, neutral | tagged |
