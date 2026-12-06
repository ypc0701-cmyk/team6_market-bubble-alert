"""Cloud-free tests for the SEC embedding storage contract."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from filing_embedding_store import (
    DIMENSIONS,
    SCHEMA,
    build_merge_sql,
    build_row,
    validate_rows,
    write_embeddings,
)


class FilingEmbeddingStoreTests(unittest.TestCase):

    def setUp(self):
        self.chunk = {
            "ticker": "NVDA",
            "cik": 1045810,
            "form": "10-K",
            "accession_no": "0001045810-26-000021",
            "filing_date": "2026-02-25",
            "report_date": "2026-01-25",
            "section": "Item 1A Risk Factors",
            "chunk_index": 1,
            "chunk_text": "SEC risk factor example.",
            "source_url": "https://www.sec.gov/",
        }

    def test_row_contract(self):
        row = build_row(self.chunk, [0.01] * DIMENSIONS)
        self.assertEqual(
            set(row), {field.name for field in SCHEMA}
        )
        self.assertEqual(len(row["embedding"]), 768)
        self.assertEqual(validate_rows([row]), 1)

    def test_invalid_vectors_rejected(self):
        with self.assertRaises(ValueError):
            build_row(self.chunk, [0.01] * 767)
        with self.assertRaises(ValueError):
            build_row(self.chunk, [float("nan")] * 768)

    def test_duplicate_keys_rejected(self):
        row = build_row(self.chunk, [0.01] * DIMENSIONS)
        with self.assertRaises(ValueError):
            validate_rows([row, row])

    def test_guard_prevents_all_cloud_calls(self):
        client = Mock()
        row = build_row(self.chunk, [0.01] * DIMENSIONS)
        with self.assertRaises(PermissionError):
            write_embeddings([row], client=client)
        client.get_table.assert_not_called()
        client.load_table_from_json.assert_not_called()

    def test_allowlisted_merge(self):
        staging = (
            "market-bubble-alert.ai_datasets."
            "filing_embeddings_stage_" + "a" * 32
        )
        sql = build_merge_sql(staging)
        self.assertIn(
            "MERGE `market-bubble-alert.ai_datasets.filing_embeddings`",
            sql,
        )
        self.assertIn("T.source_hash != S.source_hash", sql)

        with self.assertRaises(ValueError):
            build_merge_sql("market-bubble-alert.marts.model_scores")


if __name__ == "__main__":
    unittest.main()
