import json
import unittest
from unittest.mock import patch

from exporter import (
    MAX_EXPORT_BYTES,
    ExportEmptyError,
    ExportRequestError,
    build_export_payload,
    parse_export_request,
    safe_filename,
    serialize_export,
)


def make_records():
    return [
        {
            "report_date": "2026-05-20",
            "activities": [
                {"id": "id-b", "text": "Second  stored activity", "created_at": "t2", "updated_at": "t2u"},
                {"id": "id-a", "text": "First stored activity", "created_at": "t1", "updated_at": "t1u"},
            ],
        },
        {
            "report_date": "2026-05-01",
            "activities": [{"id": "id-0", "text": "Meeting with client"}],
        },
    ]


class ExportRequestTests(unittest.TestCase):
    def test_monthly_request_parsing_is_case_insensitive(self):
        request = parse_export_request(["MAY", "2026"])
        self.assertEqual(request.export_type, "monthly")
        self.assertEqual(request.month, 5)
        self.assertEqual(request.month_name, "May")
        self.assertEqual(request.year, 2026)
        self.assertEqual(request.start_date, "2026-05-01")
        self.assertEqual(request.end_date, "2026-05-31")
        self.assertEqual(request.filename, "report-manager-may-2026.json")
        self.assertEqual(request.period, {"month": "May", "year": 2026})

    def test_yearly_request_parsing(self):
        request = parse_export_request(["2026"])
        self.assertEqual(request.export_type, "yearly")
        self.assertEqual(request.start_date, "2026-01-01")
        self.assertEqual(request.end_date, "2026-12-31")
        self.assertEqual(request.filename, "report-manager-2026.json")
        self.assertEqual(request.period, {"year": 2026})

    def test_invalid_requests(self):
        for args in ([], ["may"], ["may", "2026", "extra"], ["banana", "2026"], ["may", "202"], ["may", "20x6"], ["may", "2200"]):
            with self.assertRaises(ExportRequestError):
                parse_export_request(args)

    def test_safe_filename(self):
        self.assertEqual(safe_filename("../report.json"), "report.json")
        self.assertEqual(safe_filename("a b/c.json"), "a-b-c.json")
        self.assertEqual(safe_filename(""), "export.json")


class ExportPayloadTests(unittest.TestCase):
    def test_payload_structure_counts_order_and_text_preservation(self):
        request = parse_export_request(["may", "2026"])
        payload = build_export_payload(111, request, make_records())
        self.assertEqual(payload["application"], "Report Manager")
        self.assertEqual(payload["export_type"], "monthly")
        self.assertEqual(payload["owner_id"], "111")
        self.assertEqual(payload["total_days"], 2)
        self.assertEqual(payload["total_activities"], 3)
        self.assertEqual([day["date"] for day in payload["records"]], ["2026-05-01", "2026-05-20"])
        self.assertEqual(payload["records"][1]["activities"][0]["text"], "Second  stored activity")
        self.assertEqual(payload["records"][1]["activities"][0]["id"], "id-b")
        self.assertEqual(payload["records"][1]["activities"][0]["created_at"], "t2")
        self.assertEqual(payload["records"][1]["activities"][0]["updated_at"], "t2u")
        # Stored order within a day is preserved, not re-sorted by text.
        self.assertEqual(
            [activity["id"] for activity in payload["records"][1]["activities"]],
            ["id-b", "id-a"],
        )

    def test_empty_period_raises_without_payload(self):
        request = parse_export_request(["2026"])
        with self.assertRaises(ExportEmptyError) as ctx:
            build_export_payload(111, request, [])
        self.assertIn("No activities recorded for 2026", str(ctx.exception))

    def test_serialize_export_produces_valid_utf8_json(self):
        request = parse_export_request(["may", "2026"])
        payload = build_export_payload(111, request, make_records())
        text = serialize_export(payload)
        parsed = json.loads(text)
        self.assertEqual(parsed, payload)
        self.assertIn("München", serialize_export(
            build_export_payload(111, request, [{"report_date": "2026-05-03", "activities": [{"text": "München"}]}])
        ))

    def test_serialize_export_rejects_oversized_payload(self):
        request = parse_export_request(["2026"])
        payload = build_export_payload(111, request, make_records())
        with patch("exporter.MAX_EXPORT_BYTES", 10):
            with self.assertRaises(ExportRequestError):
                serialize_export(payload)
        self.assertGreater(MAX_EXPORT_BYTES, 10)

    def test_export_excludes_unrelated_fields_and_secrets(self):
        request = parse_export_request(["2026"])
        records = make_records()
        records[0]["activities"][0]["api_key"] = "secret-api-key"
        records[0]["encrypted_content"] = "ciphertext"
        text = serialize_export(build_export_payload(111, request, records))
        self.assertNotIn("secret-api-key", text)
        self.assertNotIn("ciphertext", text)


if __name__ == "__main__":
    unittest.main()
