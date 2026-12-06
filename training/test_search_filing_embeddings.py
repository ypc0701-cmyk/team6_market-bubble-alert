"""Cloud-free regression tests for SEC filing semantic search."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from search_filing_embeddings import (
    DIMENSIONS,
    embed_question,
    search_by_vector,
)


class FilingSearchTests(unittest.TestCase):

    def setUp(self):
        self.vector = [0.01] * DIMENSIONS

    def test_query_embedding_configuration(self):
        gemini = Mock()
        gemini.models.embed_content.return_value.embeddings = [
            Mock(values=self.vector)
        ]

        result = embed_question(
            gemini,
            "What are NVIDIA's AI business risks?",
        )

        self.assertEqual(len(result), 768)

        kwargs = gemini.models.embed_content.call_args.kwargs

        self.assertEqual(
            kwargs["model"],
            "gemini-embedding-001",
        )
        self.assertEqual(
            kwargs["config"].task_type,
            "RETRIEVAL_QUERY",
        )
        self.assertEqual(
            kwargs["config"].output_dimensionality,
            768,
        )

    def test_invalid_query_embeddings_rejected(self):
        gemini = Mock()

        for invalid in (
            [0.01] * 767,
            [float("nan")] * 768,
        ):
            with self.subTest(length=len(invalid)):
                gemini.models.embed_content.return_value.embeddings = [
                    Mock(values=invalid)
                ]

                with self.assertRaises(ValueError):
                    embed_question(gemini, "Test question")

    def test_empty_question_never_calls_api(self):
        gemini = Mock()

        with self.assertRaises(ValueError):
            embed_question(gemini, "   ")

        gemini.models.embed_content.assert_not_called()

    def test_vector_search_is_parameterized(self):
        bq = Mock()
        bq.query.return_value.result.return_value = [
            {
                "ticker": "NVDA",
                "section": "Item 1A Risk Factors",
                "source_url": "https://www.sec.gov/example",
                "distance": 0.2,
            }
        ]

        matches = search_by_vector(
            bq,
            self.vector,
            ticker="nvda",
            top_k=3,
        )

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["ticker"], "NVDA")

        sql = bq.query.call_args.args[0]
        config = bq.query.call_args.kwargs["job_config"]

        self.assertIn("VECTOR_SEARCH(", sql)
        self.assertIn("distance_type => 'COSINE'", sql)
        self.assertIn("top_k => 3", sql)
        self.assertIn("@ticker", sql)
        self.assertIn("@query_embedding", sql)
        self.assertEqual(
            bq.query.call_args.kwargs["location"],
            "US",
        )

        params = {
            parameter.name: parameter
            for parameter in config.query_parameters
        }

        self.assertEqual(params["ticker"].value, "NVDA")
        self.assertEqual(
            len(params["query_embedding"].values),
            768,
        )

    def test_invalid_search_requests_never_query(self):
        bq = Mock()

        cases = (
            {"top_k": 0},
            {"top_k": 11},
            {"ticker": "NVDA'; DROP TABLE x"},
        )

        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    search_by_vector(
                        bq,
                        self.vector,
                        **kwargs,
                    )

        with self.assertRaises(ValueError):
            search_by_vector(bq, self.vector[:-1])

        bq.query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
