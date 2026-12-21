import unittest
from unittest.mock import patch

from database import DatabaseAuthorizationError, DatabaseOperationError
from reports import (
    ReportRequestError,
    format_report,
    generate_daily_ai_report_text,
    generate_daily_report_text,
    generate_monthly_report_text,
    generate_range_ai_report_text,
    generate_range_report_text,
    generate_weekly_ai_report_text,
    generate_weekly_report_text,
    resolve_daily_request,
    resolve_monthly_request,
    resolve_range_request,
    resolve_weekly_request,
)


class ReportFormattingTests(unittest.TestCase):
    def test_daily_report_format_and_totals(self):
        request = resolve_weekly_request("18-12-2026")
        # use daily request directly for exact formatting
        from reports import resolve_daily_request

        daily = resolve_daily_request("18-12-2026")
        text = format_report(
            daily,
            [
                {
                    "report_date": "2026-12-18",
                    "activities": [
                        {"text": "Completed assigned content coordination tasks."},
                        {"text": "Reviewed reel references."},
                        {"text": "Prepared thumbnail requirements."},
                    ],
                }
            ],
        )
        self.assertIn("DAILY WORK REPORT", text)
        self.assertIn("Date: 18-12-2026", text)
        self.assertIn("1. Completed assigned content coordination tasks.", text)
        self.assertIn("2. Reviewed reel references.", text)
        self.assertIn("3. Prepared thumbnail requirements.", text)
        self.assertIn("Total Days: 1", text)
        self.assertIn("Total Activities: 3", text)

    def test_daily_report_empty_day_is_graceful(self):
        from reports import resolve_daily_request

        text = format_report(resolve_daily_request("18-12-2026"), [])
        self.assertIn("No activities recorded for this date.", text)
        self.assertIn("Total Days: 0", text)
        self.assertIn("Total Activities: 0", text)

    def test_weekly_report_groups_by_date_chronologically_and_totals(self):
        req = resolve_weekly_request("18-12-2026")  # Fri; week is Mon-Sun containing date
        self.assertEqual(req.start_date, "2026-12-14")
        self.assertEqual(req.end_date, "2026-12-20")
        text = format_report(
            req,
            [
                {"report_date": "2026-12-18", "activities": [{"text": "B2"}, {"text": "B1"}]},
                {"report_date": "2026-12-16", "activities": [{"text": "A1"}]},
            ],
        )
        self.assertIn("WEEKLY WORK REPORT", text)
        self.assertIn("Period: 14-12-2026 to 20-12-2026", text)
        self.assertLess(text.find("Date: 16-12-2026"), text.find("Date: 18-12-2026"))
        self.assertIn("1. A1", text)
        self.assertIn("1. B2", text)
        self.assertIn("2. B1", text)
        self.assertIn("Total Days: 2", text)
        self.assertIn("Total Activities: 3", text)
        # No empty dates should be rendered
        self.assertNotIn("Date: 17-12-2026", text)

    def test_monthly_report_groups_and_omits_empty_dates(self):
        req = resolve_monthly_request("12-2026")
        self.assertEqual(req.start_date, "2026-12-01")
        self.assertEqual(req.end_date, "2026-12-31")
        text = format_report(
            req,
            [
                {"report_date": "2026-12-01", "activities": [{"text": "Start"}]},
                {"report_date": "2026-12-20", "activities": [{"text": "Middle"}]},
            ],
        )
        self.assertIn("MONTHLY WORK REPORT", text)
        self.assertIn("Period: December 2026", text)
        self.assertIn("Date: 01-12-2026", text)
        self.assertIn("Date: 20-12-2026", text)
        self.assertNotIn("Date: 02-12-2026", text)
        self.assertIn("Total Days: 2", text)
        self.assertIn("Total Activities: 2", text)

    def test_custom_range_report_and_multiple_activities_same_day(self):
        req = resolve_range_request("01-12-2026", "03-12-2026")
        text = format_report(
            req,
            [
                {
                    "report_date": "2026-12-02",
                    "activities": [{"text": "Task 1"}, {"text": "Task 2"}, {"text": "Task 3"}],
                }
            ],
        )
        self.assertIn("CUSTOM RANGE WORK REPORT", text)
        self.assertIn("Period: 01-12-2026 to 03-12-2026", text)
        self.assertIn("Date: 02-12-2026", text)
        self.assertIn("1. Task 1", text)
        self.assertIn("2. Task 2", text)
        self.assertIn("3. Task 3", text)
        self.assertIn("Total Days: 1", text)
        self.assertIn("Total Activities: 3", text)

    def test_empty_period_report(self):
        req = resolve_range_request("01-12-2026", "03-12-2026")
        text = format_report(req, [])
        self.assertIn("No activities recorded for this period.", text)
        self.assertIn("Total Days: 0", text)
        self.assertIn("Total Activities: 0", text)

    def test_invalid_date_and_range_validation(self):
        with self.assertRaises(ReportRequestError):
            resolve_weekly_request("31-02-2026")
        with self.assertRaises(ReportRequestError):
            resolve_monthly_request("2026-12")
        with self.assertRaises(ReportRequestError):
            resolve_range_request("20-12-2026", "01-12-2026")


class ReportGenerationTests(unittest.TestCase):
    def test_generate_daily_report_uses_database_and_owner(self):
        with patch("reports.get_report_activities", return_value={"report_date": "2026-12-20", "activities": [{"text": "A"}]}) as mock_get:
            text = generate_daily_report_text(111, "20-12-2026", settings="S", client="C")
        mock_get.assert_called_once_with(111, "2026-12-20", settings="S", client="C")
        self.assertIn("DAILY WORK REPORT", text)
        self.assertIn("1. A", text)

    def test_generate_weekly_report_uses_date_range(self):
        with patch("reports.get_report_activities_by_date_range", return_value=[]) as mock_get:
            text = generate_weekly_report_text(111, "18-12-2026", settings="S", client="C")
        mock_get.assert_called_once_with(111, "2026-12-14", "2026-12-20", settings="S", client="C")
        self.assertIn("WEEKLY WORK REPORT", text)
        self.assertIn("Period: 14-12-2026 to 20-12-2026", text)

    def test_generate_monthly_report_uses_month_range(self):
        with patch("reports.get_report_activities_by_date_range", return_value=[]) as mock_get:
            text = generate_monthly_report_text(111, "12-2026", settings="S", client="C")
        mock_get.assert_called_once_with(111, "2026-12-01", "2026-12-31", settings="S", client="C")
        self.assertIn("MONTHLY WORK REPORT", text)
        self.assertIn("Period: December 2026", text)

    def test_generate_range_report_uses_range(self):
        with patch("reports.get_report_activities_by_date_range", return_value=[]) as mock_get:
            generate_range_report_text(111, "01-12-2026", "20-12-2026", settings="S", client="C")
        mock_get.assert_called_once_with(111, "2026-12-01", "2026-12-20", settings="S", client="C")

    def test_database_and_auth_errors_propagate(self):
        with patch("reports.get_report_activities", side_effect=DatabaseAuthorizationError("Access denied.")):
            with self.assertRaises(DatabaseAuthorizationError):
                generate_daily_report_text(222, "20-12-2026")
        with patch("reports.get_report_activities_by_date_range", side_effect=DatabaseOperationError("db fail")):
            with self.assertRaises(DatabaseOperationError):
                generate_monthly_report_text(111, "12-2026")

    def test_generate_ai_report_includes_original_report_and_summary(self):
        fake_summary = unittest.mock.Mock(return_value="OVERVIEW\nSummary\nKEY ACTIVITIES\n- A\nRECURRING THEMES\n- None\nCONCLUSION\nDone")
        with patch("reports.get_report_activities", return_value={"report_date": "2026-12-20", "activities": [{"text": "A"}]}):
            text = generate_daily_ai_report_text(111, "20-12-2026", settings="S", client="C", summarizer=fake_summary)
        self.assertIn("DAILY WORK REPORT", text)
        self.assertIn("Date: 20-12-2026", text)
        self.assertIn("1. A", text)
        self.assertIn("AI SUMMARY (GENERATED FROM STORED ACTIVITIES)", text)
        self.assertIn("OVERVIEW", text)
        self.assertIn("Original activities above remain the source of truth.", text)
        fake_summary.assert_called_once()

    def test_generate_ai_report_skips_gemini_when_no_activities(self):
        fake_summary = unittest.mock.Mock()
        with patch("reports.get_report_activities_by_date_range", return_value=[]):
            text = generate_range_ai_report_text(111, "01-12-2026", "03-12-2026", settings="S", client="C", summarizer=fake_summary)
        self.assertIn("No activities recorded for this period.", text)
        self.assertIn("AI summary unavailable", text)
        fake_summary.assert_not_called()


if __name__ == "__main__":
    unittest.main()
