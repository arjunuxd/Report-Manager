import base64
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from config import get_settings
from database import (
    DatabaseAuthorizationError,
    DatabaseConfigError,
    DatabaseError,
    DatabaseOperationError,
    delete_daily_activity,
    delete_report,
    get_all_report_activities,
    get_all_report_documents_for_backup,
    get_report,
    get_report_activities,
    get_report_activities_by_date_range,
    get_reports_by_date_range,
    initialize_firebase,
    save_daily_activities,
    save_report,
    update_daily_activity,
)
from encryption import decrypt_data


class FakeSnapshot:
    def __init__(self, data=None, exists=True, doc_id="doc"):
        self._data = data
        self.exists = exists
        self.id = doc_id

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class FakeDocRef:
    def __init__(self, store, doc_id):
        self.store = store
        self.id = doc_id

    def get(self):
        data = self.store.get(self.id)
        if data is None:
            return FakeSnapshot(None, exists=False, doc_id=self.id)
        return FakeSnapshot(data, exists=True, doc_id=self.id)

    def set(self, payload):
        self.store[self.id] = dict(payload)

    def delete(self):
        self.store.pop(self.id, None)


class FakeQuery:
    def __init__(self, collection):
        self.collection = collection
        self.filters = []
        self._order_by = None
        self._limit = None
        self._start_after = None

    def where(self, field, op, value):
        self.filters.append((field, op, value))
        return self

    def order_by(self, field):
        self._order_by = field
        return self

    def limit(self, value):
        self._limit = value
        return self

    def start_after(self, snapshot):
        self._start_after = snapshot.id
        return self

    def stream(self):
        items = []
        for doc_id, data in self.collection.store.items():
            ok = True
            for field, op, value in self.filters:
                dv = data.get(field)
                if op == ">=" and not (dv >= value):
                    ok = False
                elif op == "<=" and not (dv <= value):
                    ok = False
                elif op == "==" and not (dv == value):
                    ok = False
            if ok:
                items.append(FakeSnapshot(data, exists=True, doc_id=doc_id))
        if self._order_by:
            items.sort(key=lambda s: (s.to_dict() or {}).get(self._order_by))
        if self._start_after is not None:
            ids = [snap.id for snap in items]
            if self._start_after in ids:
                items = items[ids.index(self._start_after) + 1:]
        if self._limit is not None:
            items = items[:self._limit]
        return items


class FakeCollection:
    def __init__(self):
        self.store = {}

    def document(self, doc_id):
        return FakeDocRef(self.store, doc_id)

    def where(self, field, op, value):
        q = FakeQuery(self)
        return q.where(field, op, value)

    def order_by(self, field):
        q = FakeQuery(self)
        return q.order_by(field)


class FakeFirestoreClient:
    def __init__(self):
        self._users = {}

    def collection(self, name):
        if name != "users":
            raise AssertionError("unexpected collection")
        return self

    def document(self, owner_id):
        owner_key = str(owner_id)
        if owner_key not in self._users:
            self._users[owner_key] = {"reports": FakeCollection()}
        return self._users[owner_key]["_doc"]

    # Support users/{owner}/reports/{id} traversal
    def collection(self, name):  # noqa: A003
        # Root collection call
        self._root_name = name
        return self

    def document(self, doc_id):
        # When called on root 'users' collection
        if getattr(self, "_root_name", None) == "users":
            owner_key = str(doc_id)
            if owner_key not in self._users:
                reports = FakeCollection()
                owner_doc = FakeOwnerDoc(reports)
                self._users[owner_key] = owner_doc
            return self._users[owner_key]
        raise AssertionError("unexpected document call")


class FakeOwnerDoc:
    def __init__(self, reports_collection):
        self._reports = reports_collection

    def collection(self, name):
        if name != "reports":
            raise AssertionError("unexpected subcollection")
        return self._reports


def make_settings(owner_id=12345):
    key = base64.b64encode(os.urandom(32)).decode("ascii")
    sa = {
        "type": "service_account",
        "project_id": "test-project",
        "private_key_id": "abc",
        "private_key": "-----BEGIN PRIVATE KEY-----\\nTEST\\n-----END PRIVATE KEY-----\\n",
        "client_email": "svc@test-project.iam.gserviceaccount.com",
        "client_id": "123",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    return get_settings(
        {
            "OWNER_TELEGRAM_ID": str(owner_id),
            "FIREBASE_SERVICE_ACCOUNT": json.dumps(sa),
            "ENCRYPTION_KEY": key,
        }
    ), key, sa


class DatabaseTests(unittest.TestCase):
    def test_initialize_firebase_with_valid_mocked_credentials(self):
        settings, _, _ = make_settings()
        mock_app = object()
        with patch("database.firebase_admin.get_app", side_effect=ValueError), \
             patch("database.firebase_admin.initialize_app", return_value=mock_app) as init_mock, \
             patch("database.credentials.Certificate", return_value="cred") as cert_mock:
            app = initialize_firebase(settings, app_name="test-app")
        self.assertIs(app, mock_app)
        cert_mock.assert_called_once()
        init_mock.assert_called_once()

    def test_initialize_firebase_reuses_existing_app(self):
        settings, _, _ = make_settings()
        existing = object()
        with patch("database.firebase_admin.get_app", return_value=existing) as get_app_mock, \
             patch("database.firebase_admin.initialize_app") as init_mock:
            app = initialize_firebase(settings, app_name="test-app")
        self.assertIs(app, existing)
        get_app_mock.assert_called_once_with("test-app")
        init_mock.assert_not_called()

    def test_missing_firebase_credentials_produce_safe_error(self):
        settings = get_settings({"OWNER_TELEGRAM_ID": "12345", "ENCRYPTION_KEY": base64.b64encode(os.urandom(32)).decode("ascii")})
        with self.assertRaises(DatabaseConfigError) as ctx:
            initialize_firebase(settings)
        self.assertIn("FIREBASE_SERVICE_ACCOUNT", str(ctx.exception))

    def test_invalid_firebase_credential_json_rejected(self):
        settings = get_settings(
            {
                "OWNER_TELEGRAM_ID": "12345",
                "ENCRYPTION_KEY": base64.b64encode(os.urandom(32)).decode("ascii"),
                "FIREBASE_SERVICE_ACCOUNT": "{not-json}",
            }
        )
        with self.assertRaises(DatabaseConfigError) as ctx:
            initialize_firebase(settings)
        self.assertIn("valid JSON", str(ctx.exception))

    def test_invalid_service_account_structure_rejected(self):
        bad = json.dumps({"type": "service_account", "project_id": "x"})
        settings = get_settings(
            {
                "OWNER_TELEGRAM_ID": "12345",
                "ENCRYPTION_KEY": base64.b64encode(os.urandom(32)).decode("ascii"),
                "FIREBASE_SERVICE_ACCOUNT": bad,
            }
        )
        with self.assertRaises(DatabaseConfigError) as ctx:
            initialize_firebase(settings)
        self.assertIn("missing required fields", str(ctx.exception))

    def test_unauthorized_owner_cannot_save_report(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(DatabaseAuthorizationError):
            save_report(222, "2026-12-20", "secret", settings=settings, client=client)

    def test_unauthorized_owner_cannot_get_report(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(DatabaseAuthorizationError):
            get_report(222, "2026-12-20", settings=settings, client=client)

    def test_unauthorized_owner_cannot_delete_report(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(DatabaseAuthorizationError):
            delete_report(222, "2026-12-20", settings=settings, client=client)

    def test_save_report_encrypts_before_storage(self):
        settings, key, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

        result = save_report(111, "2026-12-20", "My secret activity", settings=settings, client=client, now=now)

        stored = client._users["111"].collection("reports").store["2026-12-20"]
        self.assertEqual(stored["owner_id"], 111)
        self.assertEqual(stored["report_id"], "2026-12-20")
        self.assertEqual(stored["report_date"], "2026-12-20")
        self.assertEqual(stored["encryption_version"], "v1")
        self.assertEqual(stored["created_at"], now)
        self.assertEqual(stored["updated_at"], now)
        self.assertNotIn("content", stored)
        self.assertNotIn("My secret activity", str(stored))
        self.assertNotEqual(stored["encrypted_content"], "My secret activity")
        self.assertTrue(stored["encryption_nonce"])

        # Confirm it is actually decryptable with the right key/AAD.
        plaintext = decrypt_data(
            stored["encrypted_content"],
            key,
            nonce_b64=stored["encryption_nonce"],
            aad="report:v1|owner:111|report_id:2026-12-20",
            version="v1",
        )
        self.assertEqual(plaintext, "My secret activity")
        self.assertEqual(result["report_id"], "2026-12-20")

    def test_save_report_is_deterministic_for_same_date(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        t1 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc)

        save_report(111, "2026-12-20", "First", settings=settings, client=client, now=t1)
        save_report(111, "2026-12-20", "Updated", settings=settings, client=client, now=t2)

        store = client._users["111"].collection("reports").store
        self.assertEqual(list(store.keys()), ["2026-12-20"])
        self.assertEqual(store["2026-12-20"]["created_at"], t1)
        self.assertEqual(store["2026-12-20"]["updated_at"], t2)

    def test_get_report_decrypts_correctly(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_report(111, "2026-12-20", "Decrypted content", settings=settings, client=client)

        record = get_report(111, "2026-12-20", settings=settings, client=client)

        self.assertIsNotNone(record)
        self.assertEqual(record.owner_id, 111)
        self.assertEqual(record.report_id, "2026-12-20")
        self.assertEqual(record.report_date, "2026-12-20")
        self.assertEqual(record.content, "Decrypted content")
        self.assertEqual(record.encryption_version, "v1")

    def test_get_report_missing_returns_none(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        record = get_report(111, "2026-12-20", settings=settings, client=client)
        self.assertIsNone(record)

    def test_get_reports_by_date_range_returns_decrypted_records(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_report(111, "2026-12-19", "Day 1", settings=settings, client=client)
        save_report(111, "2026-12-20", "Day 2", settings=settings, client=client)
        save_report(111, "2026-12-21", "Day 3", settings=settings, client=client)

        records = get_reports_by_date_range(111, "2026-12-19", "2026-12-20", settings=settings, client=client)

        self.assertEqual([r.report_date for r in records], ["2026-12-19", "2026-12-20"])
        self.assertEqual([r.content for r in records], ["Day 1", "Day 2"])

    def test_delete_report_removes_existing_record(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_report(111, "2026-12-20", "To delete", settings=settings, client=client)

        deleted = delete_report(111, "2026-12-20", settings=settings, client=client)
        missing = delete_report(111, "2026-12-20", settings=settings, client=client)

        self.assertTrue(deleted)
        self.assertFalse(missing)
        self.assertIsNone(get_report(111, "2026-12-20", settings=settings, client=client))

    def test_database_failures_do_not_expose_credentials_or_report_content(self):
        settings, key, sa = make_settings(owner_id=111)
        secret_content = "TOP_SECRET_CONTENT"
        service_account_marker = sa["private_key"]

        class BrokenDoc:
            def get(self):
                raise RuntimeError(f"boom {secret_content} {service_account_marker} {key}")

        class BrokenCollection:
            def document(self, doc_id):
                return BrokenDoc()

        class BrokenClient:
            def collection(self, name):
                return self
            def document(self, doc_id):
                return self
            def collection(self, name):  # noqa
                return self

        # Simpler: patch _reports_collection to return broken doc ref
        broken_doc = MagicMock()
        broken_doc.get.side_effect = RuntimeError(f"boom {secret_content} {service_account_marker} {key}")
        broken_client = MagicMock()
        broken_client.collection.return_value.document.return_value.collection.return_value.document.return_value = broken_doc

        with self.assertRaises(DatabaseOperationError) as ctx:
            get_report(111, "2026-12-20", settings=settings, client=broken_client)
        message = str(ctx.exception)
        self.assertNotIn(secret_content, message)
        self.assertNotIn(service_account_marker, message)
        self.assertNotIn(key, message)

    def test_invalid_report_date_rejected(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(Exception):
            save_report(111, "20-12-2026", "x", settings=settings, client=client)

    def test_save_daily_activities_creates_structured_encrypted_record(self):
        settings, key, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

        result = save_daily_activities(
            111,
            "2026-12-20",
            ["Christmas reel editing", "Thumbnail design"],
            settings=settings,
            client=client,
            now=now,
        )

        stored = client._users["111"].collection("reports").store["2026-12-20"]
        self.assertNotIn("Christmas reel editing", str(stored))
        plaintext = decrypt_data(
            stored["encrypted_content"],
            key,
            nonce_b64=stored["encryption_nonce"],
            aad="report:v1|owner:111|report_id:2026-12-20",
            version="v1",
        )
        payload = json.loads(plaintext)
        self.assertEqual(payload["schema_version"], 2)
        self.assertEqual(payload["report_date"], "2026-12-20")
        self.assertEqual([a["text"] for a in payload["activities"]], ["Christmas reel editing", "Thumbnail design"])
        self.assertEqual(result["activities_added"], 2)
        self.assertEqual(result["total_activities"], 2)

    def test_save_daily_activities_appends_without_overwriting_same_date(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        t1 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc)

        save_daily_activities(111, "2026-12-20", ["First"], settings=settings, client=client, now=t1)
        save_daily_activities(111, "2026-12-20", ["Second", "Third"], settings=settings, client=client, now=t2)

        report = get_report_activities(111, "2026-12-20", settings=settings, client=client)
        self.assertIsNotNone(report)
        self.assertEqual([a["text"] for a in report["activities"]], ["First", "Second", "Third"])
        self.assertEqual(report["created_at"], t1)
        self.assertEqual(report["updated_at"], t2)

    def test_get_report_activities_supports_legacy_plaintext_record(self):
        settings, key, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        # Simulate a Phase 3 record saved as plain content.
        save_report(111, "2026-12-20", "Legacy plain activity", settings=settings, client=client)
        report = get_report_activities(111, "2026-12-20", settings=settings, client=client)
        self.assertIsNotNone(report)
        self.assertEqual(report["report_date"], "2026-12-20")
        self.assertEqual(len(report["activities"]), 1)
        self.assertEqual(report["activities"][0]["text"], "Legacy plain activity")

    def test_update_daily_activity_updates_only_selected_entry(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        t1 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 20, 12, 5, tzinfo=timezone.utc)
        save_daily_activities(111, "2026-12-20", ["One", "Two"], settings=settings, client=client, now=t1)

        result = update_daily_activity(111, "2026-12-20", 2, "Two updated", settings=settings, client=client, now=t2)
        report = get_report_activities(111, "2026-12-20", settings=settings, client=client)

        self.assertEqual(result["activity_index"], 2)
        self.assertEqual([a["text"] for a in report["activities"]], ["One", "Two updated"])
        self.assertEqual(report["updated_at"], t2)
        self.assertEqual(report["created_at"], t1)

    def test_delete_daily_activity_removes_selected_entry_and_keeps_others(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["One", "Two", "Three"], settings=settings, client=client)

        result = delete_daily_activity(111, "2026-12-20", 2, settings=settings, client=client)
        report = get_report_activities(111, "2026-12-20", settings=settings, client=client)

        self.assertFalse(result["deleted_report"])
        self.assertEqual(result["total_activities"], 2)
        self.assertEqual([a["text"] for a in report["activities"]], ["One", "Three"])

    def test_delete_last_daily_activity_removes_report_document(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["Only one"], settings=settings, client=client)

        result = delete_daily_activity(111, "2026-12-20", 1, settings=settings, client=client)

        self.assertTrue(result["deleted_report"])
        self.assertIsNone(get_report_activities(111, "2026-12-20", settings=settings, client=client))
        self.assertIsNone(get_report(111, "2026-12-20", settings=settings, client=client))

    def test_activity_crud_rejects_invalid_inputs_and_unauthorized_owner(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["One"], settings=settings, client=client)

        with self.assertRaises(DatabaseAuthorizationError):
            get_report_activities(222, "2026-12-20", settings=settings, client=client)
        with self.assertRaises(DatabaseAuthorizationError):
            save_daily_activities(222, "2026-12-20", ["x"], settings=settings, client=client)
        with self.assertRaises(DatabaseAuthorizationError):
            update_daily_activity(222, "2026-12-20", 1, "x", settings=settings, client=client)
        with self.assertRaises(DatabaseAuthorizationError):
            delete_daily_activity(222, "2026-12-20", 1, settings=settings, client=client)

        with self.assertRaises(Exception):
            save_daily_activities(111, "2026-12-20", [""], settings=settings, client=client)
        with self.assertRaises(Exception):
            update_daily_activity(111, "2026-12-20", 0, "x", settings=settings, client=client)
        with self.assertRaises(Exception):
            delete_daily_activity(111, "2026-12-20", 99, settings=settings, client=client)

    def test_get_report_activities_by_date_range_returns_structured_days_in_order(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["Day 2"], settings=settings, client=client)
        save_daily_activities(111, "2026-12-19", ["Day 1"], settings=settings, client=client)
        save_daily_activities(111, "2026-12-21", ["Day 3"], settings=settings, client=client)

        records = get_report_activities_by_date_range(111, "2026-12-19", "2026-12-20", settings=settings, client=client)

        self.assertEqual([r["report_date"] for r in records], ["2026-12-19", "2026-12-20"])
        self.assertEqual([r["activities"][0]["text"] for r in records], ["Day 1", "Day 2"])

    def test_get_report_activities_by_date_range_rejects_invalid_or_reversed_ranges(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(Exception):
            get_report_activities_by_date_range(111, "20-12-2026", "21-12-2026", settings=settings, client=client)
        with self.assertRaises(Exception):
            get_report_activities_by_date_range(111, "2026-12-21", "2026-12-20", settings=settings, client=client)

    def test_get_report_activities_by_date_range_requires_owner(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(DatabaseAuthorizationError):
            get_report_activities_by_date_range(222, "2026-12-01", "2026-12-31", settings=settings, client=client)

    def test_get_all_report_activities_paginates_without_omitting_records(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["Day 2"], settings=settings, client=client)
        save_daily_activities(111, "2026-12-19", ["Day 1"], settings=settings, client=client)
        save_daily_activities(111, "2026-12-21", ["Day 3"], settings=settings, client=client)

        records = get_all_report_activities(111, settings=settings, client=client, page_size=2)

        self.assertEqual(
            [r["report_date"] for r in records],
            ["2026-12-19", "2026-12-20", "2026-12-21"],
        )
        self.assertEqual([r["activities"][0]["text"] for r in records], ["Day 1", "Day 2", "Day 3"])

    def test_get_all_report_helpers_require_owner(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        with self.assertRaises(DatabaseAuthorizationError):
            get_all_report_activities(222, settings=settings, client=client)
        with self.assertRaises(DatabaseAuthorizationError):
            get_all_report_documents_for_backup(222, settings=settings, client=client)

    def test_backup_documents_are_encrypted_metadata_only(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["Secret activity"], settings=settings, client=client)

        documents = get_all_report_documents_for_backup(111, settings=settings, client=client, page_size=1)

        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["report_date"], "2026-12-20")
        self.assertIn("encrypted_content", documents[0])
        self.assertIn("encryption_nonce", documents[0])
        self.assertNotIn("content", documents[0])
        self.assertNotIn("activities", documents[0])
        self.assertNotIn("Secret activity", str(documents[0]))

    def test_backup_documents_reject_plaintext_records_and_bad_page_size(self):
        settings, _, _ = make_settings(owner_id=111)
        client = FakeFirestoreClient()
        save_daily_activities(111, "2026-12-20", ["Activity"], settings=settings, client=client)
        collection = client._users["111"].collection("reports")
        stored = dict(collection.store["2026-12-20"])
        stored["content"] = " plaintext should never be backed up"
        collection.store["2026-12-20"] = stored

        with self.assertRaises(DatabaseOperationError):
            get_all_report_documents_for_backup(111, settings=settings, client=client)
        with self.assertRaises(DatabaseError):
            get_all_report_documents_for_backup(111, settings=settings, client=client, page_size=0)


if __name__ == "__main__":
    unittest.main()
