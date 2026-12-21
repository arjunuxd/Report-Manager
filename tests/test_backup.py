import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    BackupEmptyError,
    BackupError,
    BackupIntegrityError,
    backup_filename,
    build_backup_payload,
    parse_backup_payload,
    records_digest,
    serialize_backup,
    validate_backup_payload,
)


def make_documents():
    return [
        {
            "report_id": "2026-05-01",
            "owner_id": 111,
            "report_date": "2026-05-01",
            "encrypted_content": "ciphertext-base64-1",
            "encryption_nonce": "nonce-base64-1",
            "encryption_version": "v1",
            "created_at": datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc),
            "updated_at": "2026-05-01T09:10:00+00:00",
        },
        {
            "report_id": "2026-05-20",
            "owner_id": 111,
            "report_date": "2026-05-20",
            "encrypted_content": "ciphertext-base64-2",
            "encryption_nonce": "nonce-base64-2",
            "encryption_version": "v1",
        },
    ]


class BackupModuleTests(unittest.TestCase):
    def test_payload_preserves_encrypted_records_and_metadata(self):
        documents = make_documents()
        payload = build_backup_payload(111, documents)
        self.assertEqual(payload["format"], BACKUP_FORMAT)
        self.assertEqual(payload["version"], BACKUP_VERSION)
        self.assertEqual(payload["application"], "Report Manager")
        self.assertEqual(payload["owner_id"], "111")
        self.assertEqual(payload["record_count"], 2)
        self.assertEqual(payload["records"][0]["encrypted_content"], "ciphertext-base64-1")
        self.assertEqual(payload["records"][0]["encryption_nonce"], "nonce-base64-1")
        self.assertEqual(payload["records"][0]["encryption_version"], "v1")
        self.assertEqual(payload["records"][0]["created_at"], "2026-05-01T09:00:00+00:00")
        self.assertEqual(payload["records"][0]["updated_at"], "2026-05-01T09:10:00+00:00")
        self.assertEqual(payload["encryption"]["algorithm"], "AES-256-GCM")
        self.assertEqual(payload["integrity"]["algorithm"], "sha256")
        self.assertTrue(validate_backup_payload(payload, expected_owner_id=111))
        # Input records are not modified.
        self.assertIsInstance(documents[0]["created_at"], datetime)

    def test_integrity_detects_tampering(self):
        payload = build_backup_payload(111, make_documents())
        payload["records"][0]["encrypted_content"] = "tampered"
        with self.assertRaises(BackupIntegrityError):
            validate_backup_payload(payload, expected_owner_id=111)
        with self.assertRaises(BackupIntegrityError):
            parse_backup_payload(json.dumps(payload), expected_owner_id=111)

    def test_wrong_owner_or_version_rejected(self):
        payload = build_backup_payload(111, make_documents())
        with self.assertRaises(BackupIntegrityError):
            validate_backup_payload(payload, expected_owner_id=999)
        payload2 = build_backup_payload(111, make_documents())
        payload2["version"] = 99
        with self.assertRaises(BackupIntegrityError):
            validate_backup_payload(payload2)

    def test_forbidden_fields_rejected(self):
        documents = make_documents()
        documents[0]["api_key"] = "secret-api-key"
        with self.assertRaises(BackupError):
            build_backup_payload(111, documents)

        payload = build_backup_payload(111, make_documents())
        payload["records"][0]["plaintext"] = "secret"
        with self.assertRaises(BackupIntegrityError):
            validate_backup_payload(payload)

    def test_empty_database_raises(self):
        with self.assertRaises(BackupEmptyError):
            build_backup_payload(111, [])

    def test_serialized_backup_contains_no_credentials_or_plaintext(self):
        payload = build_backup_payload(111, make_documents())
        text = serialize_backup(payload)
        parsed = json.loads(text)
        self.assertEqual(parsed, payload)
        self.assertNotIn("api_key", text)
        self.assertNotIn("private_key", text)
        self.assertNotIn("ENCRYPTION_KEY", text)
        self.assertNotIn("test-token", text)
        self.assertNotIn("activities", text)
        self.assertIn("ciphertext-base64-1", text)

    def test_backup_size_limit_enforced(self):
        payload = build_backup_payload(111, make_documents())
        with patch("backup.MAX_BACKUP_BYTES", 10):
            with self.assertRaises(BackupError):
                serialize_backup(payload)

    def test_digest_is_deterministic_and_order_independent(self):
        documents = make_documents()
        first = records_digest(documents)
        self.assertEqual(first, records_digest(list(reversed(documents))))

    def test_backup_filename_is_path_safe(self):
        self.assertEqual(backup_filename("2026-12-20"), "report-manager-backup-2026-12-20.json")
        unsafe = backup_filename("../../etc")
        self.assertTrue(unsafe.startswith("report-manager-backup-"))
        self.assertTrue(unsafe.endswith(".json"))
        self.assertNotIn("/", unsafe)
        self.assertNotIn("..", unsafe)


if __name__ == "__main__":
    unittest.main()
