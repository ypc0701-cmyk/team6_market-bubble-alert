"""Conservative local prefilter for company-specific financial headlines."""

import re
from dataclasses import dataclass
from enum import Enum


class RelevanceDecision(str, Enum):
    candidate = "candidate"
    ambiguous = "ambiguous"
    no_explicit_match = "no_explicit_match"


@dataclass(frozen=True)
class RelevanceResult:
    decision: RelevanceDecision
    matched_reference: str | None


COMPANY_ALIASES = {
    "NVDA": ("NVIDIA",),
    "MSFT": ("Microsoft", "Azure"),
    "GOOGL": ("Google", "Alphabet", "Waymo", "YouTube", "DeepMind"),
    "META": ("Meta Platforms", "Meta", "Facebook", "Instagram"),
    "AMZN": ("Amazon", "AWS"),
    "AVGO": ("Broadcom",),
    "ORCL": ("Oracle",),
    "CRWV": ("CoreWeave",),
    "NBIS": ("Nebius",),
    "IREN": ("IREN Limited", "Iris Energy"),
    "APLD": ("Applied Digital",),
    "WULF": ("TeraWulf",),
    "CIFR": ("Cipher Mining",),
    "SMCI": ("Super Micro Computer", "Supermicro"),
    "AI": ("C3.ai", "C3 AI"),
    "SOUN": ("SoundHound",),
    "BBAI": ("BigBear.ai", "BigBear AI"),
    "SPCX": ("SPCX",),
}

AMBIGUOUS_TICKERS = {"AI", "META", "IREN"}

def contains_phrase(text: str, phrase: str) -> bool:
    return bool(
        re.search(
            r"(?<![A-Za-z0-9])"
            + re.escape(phrase)
            + r"(?![A-Za-z0-9])",
            text,
            flags=re.IGNORECASE,
        )
    )


def prefilter_headline(ticker: str, headline: str) -> RelevanceResult:
    ticker = ticker.strip().upper()
    headline = headline.strip()

    if ticker not in COMPANY_ALIASES:
        raise ValueError(f"Unsupported ticker: {ticker}")

    if not headline:
        return RelevanceResult(
            RelevanceDecision.no_explicit_match, None
        )

    for alias in COMPANY_ALIASES[ticker]:
        if contains_phrase(headline, alias):
            return RelevanceResult(
                RelevanceDecision.candidate, alias
            )

    # Dollar-prefixed tickers are explicit stock references.
    if contains_phrase(headline, f"${ticker}"):
        return RelevanceResult(
            RelevanceDecision.candidate, f"${ticker}"
        )

    # Uppercase ticker references are useful but can be ambiguous.
    if re.search(
        rf"(?<![A-Za-z0-9]){re.escape(ticker)}(?![A-Za-z0-9])",
        headline,
    ):
        if ticker in AMBIGUOUS_TICKERS:
            return RelevanceResult(
                RelevanceDecision.ambiguous, ticker
            )
        return RelevanceResult(
            RelevanceDecision.candidate, ticker
        )

    return RelevanceResult(
        RelevanceDecision.no_explicit_match, None
    )



@dataclass(frozen=True)
class NewsItemRelevanceResult:
    """Relevance decision with the field that triggered the match."""

    decision: RelevanceDecision
    matched_reference: str | None
    match_source: str


def prefilter_news_item(
    ticker: str,
    headline: str,
    summary: str | None = None,
) -> NewsItemRelevanceResult:
    """Use headline first, then summary as a fallback.

    This is a candidate-selection heuristic, not a final
    determination of company relevance.
    """

    headline_result = prefilter_headline(ticker, headline)

    if headline_result.decision != RelevanceDecision.no_explicit_match:
        return NewsItemRelevanceResult(
            decision=headline_result.decision,
            matched_reference=headline_result.matched_reference,
            match_source="headline",
        )

    if summary and summary.strip():
        summary_result = prefilter_headline(ticker, summary)

        if summary_result.decision != RelevanceDecision.no_explicit_match:
            return NewsItemRelevanceResult(
                decision=summary_result.decision,
                matched_reference=summary_result.matched_reference,
                match_source="summary",
            )

    return NewsItemRelevanceResult(
        decision=RelevanceDecision.no_explicit_match,
        matched_reference=None,
        match_source="none",
    )
