"""Local regression tests for Phase 3 news tagging. No cloud calls."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from news_tagging_batch import TaggedHeadline, tag_headlines
from news_tagging_output import (
    MODEL_VERSION,
    NEWS_TAG_SCHEMA,
    PROMPT_VERSION,
    result_to_row,
)
from news_tagging_schema import NewsTag


class NewsTaggingTests(unittest.TestCase):

    def setUp(self):
        self.client = Mock()

        self.tag = NewsTag(
            company_relevant=True,
            event_type="partnership",
            sentiment="positive",
            confidence=0.95,
            explanation="An explicitly announced partnership.",
        )

        self.client.models.generate_content.return_value.parsed = self.tag

    def test_prompt_and_schema_contract(self):
        self.assertEqual(PROMPT_VERSION, "news-v4")
        self.assertEqual(MODEL_VERSION, "gemini-3.5-flash-lite")

        names = [field.name for field in NEWS_TAG_SCHEMA]

        self.assertEqual(len(names), 16)
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("match_source", names)

    def test_headline_summary_and_skip_routing(self):
        records = [
            {
                "ticker": "NVDA",
                "headline": "NVIDIA announces a strategic partnership",
                "summary": "NVIDIA confirmed the agreement.",
            },
            {
                "ticker": "META",
                "headline": "Amazon negotiates Muse AI access",
                "summary": "Amazon is negotiating with Meta.",
            },
            {
                "ticker": "NVDA",
                "headline": "Broad market update",
                "summary": "General economic commentary.",
            },
        ]

        results, stats = tag_headlines(
            client=self.client,
            records=records,
            company_names={
                "NVDA": "NVIDIA",
                "META": "Meta Platforms",
            },
        )

        self.assertEqual(
            [r.match_source for r in results],
            ["headline", "summary", "none"],
        )

        self.assertEqual(
            [r.status for r in results],
            ["tagged", "tagged", "skipped_no_explicit_match"],
        )

        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["gemini_requests"], 2)
        self.assertEqual(stats["skipped"], 1)

        self.assertEqual(
            self.client.models.generate_content.call_count,
            2,
        )

        second_call = (
            self.client.models.generate_content.call_args_list[1]
        )

        payload = json.loads(second_call.kwargs["contents"])

        self.assertIn("Meta", payload["summary"])

    def test_bigquery_row_preserves_match_source(self):
        source = {
            "ticker": "META",
            "news_id": 12345,
            "headline": "Amazon negotiates Muse AI access",
            "published_date": "2026-12-03",
        }

        result = TaggedHeadline(
            ticker="META",
            headline=source["headline"],
            status="tagged",
            prefilter_decision="candidate",
            match_source="summary",
            tag=self.tag,
        )

        row = result_to_row(source, result)

        self.assertEqual(row["ticker"], "META")
        self.assertEqual(row["news_id"], 12345)
        self.assertEqual(row["match_source"], "summary")
        self.assertEqual(row["prompt_version"], "news-v4")
        self.assertEqual(row["status"], "tagged")

        self.assertEqual(
            set(row),
            {field.name for field in NEWS_TAG_SCHEMA},
        )

    def test_gemini_failure_preserves_metadata(self):
        self.client.models.generate_content.side_effect = (
            RuntimeError("Simulated API failure")
        )

        results, stats = tag_headlines(
            client=self.client,
            records=[{
                "ticker": "META",
                "headline": "Amazon negotiates Muse AI access",
                "summary": "Meta is in negotiations with Amazon.",
            }],
            company_names={"META": "Meta Platforms"},
        )

        self.assertEqual(stats["errors"], 1)
        self.assertEqual(results[0].status, "error")
        self.assertEqual(results[0].match_source, "summary")
        self.assertIn("API failure", results[0].error)


    def test_subsidiary_and_brand_aliases(self):
        from news_relevance import prefilter_news_item

        examples = [
            ("GOOGL", "Waymo expands autonomous taxi services"),
            ("GOOGL", "YouTube launches a new feature"),
            ("GOOGL", "DeepMind announces AI research"),
            ("MSFT", "Azure announces new cloud capabilities"),
        ]

        for ticker, headline in examples:
            with self.subTest(ticker=ticker, headline=headline):
                result = prefilter_news_item(ticker, headline)
                self.assertEqual(result.decision.value, "candidate")
                self.assertEqual(result.match_source, "headline")

    def test_multi_company_prompt_rule(self):
        from pathlib import Path

        source = Path(__file__).with_name(
            "gemini_news_tagger.py"
        ).read_text(encoding="utf-8-sig")

        self.assertIn(
            "A headline listing multiple companies",
            source,
        )
        self.assertIn(
            "without specific information about the target company",
            source,
        )


    def test_production_merge_target_validation(self):
        from news_tagging_store import build_merge_sql

        sql = build_merge_sql(
            "market-bubble-alert.ai_datasets.news_tags_stage_test",
            target_table="market-bubble-alert.ai_datasets.news_tags",
        )

        self.assertIn(
            "MERGE `market-bubble-alert.ai_datasets.news_tags`",
            sql,
        )
        self.assertIn("WHEN NOT MATCHED THEN", sql)

        with self.assertRaises(ValueError):
            build_merge_sql(
                "market-bubble-alert.ai_datasets.news_tags_stage_test",
                target_table="market-bubble-alert.marts.model_scores",
            )

        with self.assertRaises(ValueError):
            build_merge_sql(
                "market-bubble-alert.marts_dev.news_tags_stage_test",
                target_table="market-bubble-alert.ai_datasets.news_tags",
            )

    def test_production_write_requires_explicit_authorization(self):
        from news_tagging_writer import (
            PRODUCTION_TARGET,
            TARGET,
            write_news_tags,
        )

        record = {
            "ticker": "META",
            "news_id": 12345,
            "headline": "Amazon negotiates Muse AI access",
            "published_date": "2026-12-03",
        }

        result = TaggedHeadline(
            ticker="META",
            headline=record["headline"],
            status="tagged",
            prefilter_decision="candidate",
            match_source="summary",
            tag=self.tag,
        )

        rows = [result_to_row(record, result)]
        client = Mock()
        client.project = "market-bubble-alert"

        for target, kwargs in [
            (PRODUCTION_TARGET, {}),
            (PRODUCTION_TARGET, {"allow_dev_write": True}),
            (TARGET, {"allow_prod_write": True}),
        ]:
            with self.subTest(target=target, kwargs=kwargs):
                with self.assertRaises(PermissionError):
                    write_news_tags(
                        rows,
                        client=client,
                        target_table=target,
                        **kwargs,
                    )

        client.get_table.assert_not_called()
        client.load_table_from_json.assert_not_called()


    def test_actual_gemini_model_version_is_recorded(self):
        self.client.models.generate_content.return_value.model_version = (
            "gemini-3.5-flash-lite-revision-test"
        )

        source = {
            "ticker": "NVDA",
            "news_id": 999,
            "headline": "NVIDIA announces an AI partnership",
            "summary": "NVIDIA confirmed the agreement.",
            "published_date": "2026-12-04",
        }

        results, stats = tag_headlines(
            client=self.client,
            records=[source],
            company_names={"NVDA": "NVIDIA"},
        )

        row = result_to_row(source, results[0])

        self.assertEqual(stats["tagged"], 1)
        self.assertEqual(
            row["model_version"],
            "gemini-3.5-flash-lite-revision-test",
        )
        self.assertEqual(row["prompt_version"], "news-v4")


if __name__ == "__main__":
    unittest.main()
