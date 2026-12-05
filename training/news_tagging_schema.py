"""Validated structured output for Phase 3 financial news tagging."""

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class NewsEvent(str, Enum):
    earnings = "earnings"
    product_launch = "product_launch"
    partnership = "partnership"
    financing = "financing"
    regulation = "regulation"
    litigation = "litigation"
    leadership = "leadership"
    acquisition = "acquisition"
    market_movement = "market_movement"
    other = "other"
    not_relevant = "not_relevant"


class NewsSentiment(str, Enum):
    positive = "positive"
    negative = "negative"
    neutral = "neutral"
    not_applicable = "not_applicable"


class NewsTag(BaseModel):
    """One Gemini classification for one company-headline pair."""

    model_config = ConfigDict(extra="forbid")

    company_relevant: bool = Field(
        description=(
            "True only when the headline directly concerns "
            "the specified company."
        )
    )

    event_type: NewsEvent = Field(
        description="Primary event described in the headline."
    )

    sentiment: NewsSentiment = Field(
        description="Headline sentiment toward the specified company."
    )

    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence in the classification, between 0 and 1."
    )

    explanation: str = Field(
        min_length=1,
        max_length=300,
        description="Brief explanation grounded only in the headline."
    )

    @model_validator(mode="after")
    def check_relevance_consistency(self):
        if not self.company_relevant:
            if self.event_type != NewsEvent.not_relevant:
                raise ValueError(
                    "Irrelevant headlines must use not_relevant."
                )
            if self.sentiment != NewsSentiment.not_applicable:
                raise ValueError(
                    "Irrelevant headlines must use not_applicable."
                )
        else:
            if self.event_type == NewsEvent.not_relevant:
                raise ValueError(
                    "Relevant headlines require an event category."
                )
            if self.sentiment == NewsSentiment.not_applicable:
                raise ValueError(
                    "Relevant headlines require a sentiment."
                )

        return self
