"""Gemini-based structured classification of company news headlines."""



import json



from google.genai import types

from pydantic import ValidationError



from news_tagging_schema import NewsTag





DEFAULT_MODEL = "gemini-3.5-flash-lite"





def classify_headline(

    client,

    ticker: str,

    company_name: str,

    headline: str,

    model: str = DEFAULT_MODEL,

    summary: str | None = None,
    return_model_info: bool = False,
) -> NewsTag | tuple[NewsTag, str]:

    """Classify company news using headline and optional summary."""



    ticker = ticker.strip().upper()

    company_name = company_name.strip()

    headline = headline.strip()

    summary = (summary or "").strip()



    if not ticker or not company_name or not headline:

        raise ValueError(

            "ticker, company_name, and headline are required"

        )



    instructions = (

        "You classify financial news for a target company. "

        "Use only the supplied headline and summary; do not use outside knowledge. "

        "Company relevance requires substantive information about the company's "

        "business, products, operations, leadership, finances, strategy, or stock. "

        "A passing mention, ETF holding, retail listing, historical comparison, "

        "or inclusion in a list of companies is insufficient by itself. "
        "A headline listing multiple companies moving together in the market, ""without specific information about the target company, is not relevant. ""For example, a headline saying NVIDIA, Broadcom, and AMD all rose ""without explaining a company-specific development is not relevant ""to any of them. "

        "Do not confuse third-party actions with actions of the target company. "

        "Do not confuse ticker symbols with ordinary words. "

        "Investor purchases or sales of existing shares are not company financing. "

        "Financing requires financing activity by the company itself. "

        "Classify partnership only when an agreement has been reached, "

        "a partnership has been announced, or an active business "

        "collaboration is explicitly confirmed. "

        "Negotiations, proposed agreements, exploratory discussions, "

        "and potential partnerships are not completed partnerships. "

        "If such discussions are substantively relevant to the target "

        "company but no agreement is confirmed, classify event_type "

        "as other. Do not infer an agreement from speculation. "

        "A product_launch requires an explicitly described new product, service, "

        "feature, or launch, not merely a mention of existing products or contracts. "

        "Leadership events require substantive executive changes, not anecdotes. "

        "Use other when a relevant event fits no specific category. "

        "For irrelevant news, set company_relevant=false, "

        "event_type=not_relevant, and sentiment=not_applicable. "

        "Assess sentiment conservatively; use neutral when impact is unclear. "

        "Do not invent facts. Keep explanations concise."

    )



    payload = json.dumps(

        {

            "ticker": ticker,

            "company_name": company_name,

            "headline": headline,

            "summary": summary,

        },

        ensure_ascii=False,

    )



    response = client.models.generate_content(

        model=model,

        contents=payload,

        config=types.GenerateContentConfig(

            system_instruction=instructions,

            temperature=0,

            response_mime_type="application/json",

            response_schema=NewsTag,

        ),

    )



    returned_version = getattr(response, "model_version", None)

    actual_model = (
        returned_version
        if isinstance(returned_version, str)
        and returned_version.strip()
        else model
    )

    def finish(tag):
        validated = NewsTag.model_validate(tag)
        if return_model_info:
            return validated, actual_model
        return validated

    parsed = response.parsed



    if isinstance(parsed, NewsTag):

        return finish(parsed.model_dump())



    if isinstance(parsed, dict):

        return finish(parsed)



    if response.text:

        try:

            return finish(NewsTag.model_validate_json(response.text))

        except ValidationError as exc:

            raise ValueError(

                "Gemini returned an invalid news classification"

            ) from exc



    raise ValueError("Gemini returned no structured classification")
