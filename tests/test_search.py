import unittest
from unittest.mock import patch

from database import DatabaseOperationError
from search import (
    MAX_SEARCH_QUERY_CHARS,
    MAX_SEARCH_RESULTS,
    SearchRequestError,
    format_search_results,
    search_activities,
    validate_query,
)


def make_records():
    return [
        {
            "report_date": "2026-05-20",
            "activities": [
                {"id": "id-2", "text": "Reviewed reel references"},
                {"id": "id-3", "text": "Unrelated task"},
                {"id": "id-4", "text": "REEL client sync"},
            ],
            "encrypted_content": "ciphertext-must-not-leak",
        },
        {
            "report_date": "2026-05-01",
            "activities": [{"id": "id-1", "text": "Prepared reel edit plan"}],
        },
    ]


class SearchModuleTests(unittest.TestCase):
    def test_case_insensitive_matches_are_chronological_with_full_text(self):
        matches = search_activities(111, "ReEl", records=make_records())
        self.assertEqual(
            [m["report_date"] for m in matches],
            ["2026-05-01", "2026-05-20", "2026-05-20"],
        )
        self.assertEqual(matches[0]["text"], "Prepared reel edit plan")
        self.assertEqual(matches[1]["text"], "Reviewed reel references")
        self.assertEqual(matches[2]["text"], "REEL client sync")
        self.assertEqual([m["activity_index"] for m in matches], [1, 1, 3])

    def test_multiple_matches_on_same_date_keep_stored_order(self):
        matches = search_activities(111, "reel", records=make_records())
        may_20 = [m for m in matches if m["report_date"] == "2026-05-20"]
        self.assertEqual([m["activity_index"] for m in may_20], [1, 3])

    def test_results_contain_no_encryption_or_internal_fields(self):
        matches = search_activities(111, "reel", records=make_records())
        for match in matches:
            self.assertNotIn("encrypted_content", match)
            self.assertNotIn("encrypted_content", str(match))
            self.assertNotIn("ciphertext-must-not-leak", str(match))

    def test_empty_query_is_rejected(self):
        for value in ("", "   "):
            with self.assertRaises(SearchRequestError):
                validate_query(value)

    def test_long_query_is_rejected(self):
        with self.assertRaises(SearchRequestError) as ctx:
            validate_query("x" * (MAX_SEARCH_QUERY_CHARS + 1))
        self.assertIn("too long", str(ctx.exception))

    def test_no_results_formatting(self):
        self.assertIn("No activities found", format_search_results("missing", []))

    def test_formatting_includes_dates_full_text_and_truncation_note(self):
        matches = [
            {"report_date": "2026-05-01", "activity_index": 1, "text": "First matching activity"},
            {"report_date": "2026-05-20", "activity_index": 2, "text": "Second matching activity"},
        ]
        text = format_search_results("match", matches)
        self.assertIn("Date: 01-05-2026", text)
        self.assertIn("Date: 20-05-2026", text)
        self.assertIn("1. First matching activity", text)
        self.assertIn("2. Second matching activity", text)
        self.assertLess(text.find("01-05-2026"), text.find("20-05-2026"))
        truncated = format_search_results("match", matches, truncated=True)
        self.assertIn(f"first {MAX_SEARCH_RESULTS} matches", truncated)

    def test_database_layer_is_used_and_errors_propagate(self):
        with patch("search.get_all_report_activities", return_value=make_records()) as db_mock:
            matches = search_activities(111, "reel", settings="S", client="C")
        db_mock.assert_called_once_with(111, settings="S", client="C")
        self.assertEqual(len(matches), 3)

        with patch("search.get_all_report_activities", side_effect=DatabaseOperationError("db fail")):
            with self.assertRaises(DatabaseOperationError):
                search_activities(111, "reel")


if __name__ == "__main__":
    unittest.main()
