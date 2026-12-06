"""Batch news tagging with local relevance filtering and Gemini."""

from collections import Counter
from dataclasses import dataclass
from typing import Any

from gemini_news_tagger import DEFAULT_MODEL, classify_headline
from news_relevance import (
    RelevanceDecision,
    prefilter_news_item,
)
from news_tagging_schema import NewsTag


@dataclass
class TaggedHeadline:
    ticker: str
    headline: str
    status: str
    prefilter_decision: str
    tag: NewsTag | None = None
    error: str | None = None
    match_source: str = "none"
    model_version: str | None = None


def tag_headlines(
    client: Any,
    records: list[dict],
    company_names: dict[str, str],
    model: str = DEFAULT_MODEL,
) -> tuple[list[TaggedHeadline], dict]:
    """Tag news using headline-first, summary-fallback filtering."""

    results = []
    stats = Counter()

    for record in records:
        ticker = str(record["ticker"]).strip().upper()
        headline = str(record["headline"]).strip()
        summary = str(record.get("summary") or "").strip()

        if ticker not in company_names:
            raise ValueError(f"Missing company name for {ticker}")

        prefilter = prefilter_news_item(
            ticker,
            headline,
            summary,
        )

        if prefilter.decision == RelevanceDecision.no_explicit_match:
            results.append(
                TaggedHeadline(
                    ticker=ticker,
                    headline=headline,
                    status="skipped_no_explicit_match",
                    prefilter_decision=prefilter.decision.value,
                    match_source=prefilter.match_source,
                    model_version=model,
                )
            )
            stats["skipped"] += 1
            continue

        stats["gemini_requests"] += 1

        try:
            tag, actual_model = classify_headline(
                client=client,
                ticker=ticker,
                company_name=company_names[ticker],
                headline=headline,
                summary=summary,
                model=model,
                return_model_info=True,
            )

            results.append(
                TaggedHeadline(
                    ticker=ticker,
                    headline=headline,
                    status="tagged",
                    prefilter_decision=prefilter.decision.value,
                    tag=tag,
                    match_source=prefilter.match_source,
                    model_version=actual_model,
                )
            )

            stats["tagged"] += 1

            if tag.company_relevant:
                stats["relevant"] += 1
            else:
                stats["irrelevant"] += 1

        except Exception as exc:
            results.append(
                TaggedHeadline(
                    ticker=ticker,
                    headline=headline,
                    status="error",
                    prefilter_decision=prefilter.decision.value,
                    error=str(exc),
                    match_source=prefilter.match_source,
                    model_version=model,
                )
            )
            stats["errors"] += 1

    stats["total"] = len(records)

    return results, dict(stats)
