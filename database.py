"""Firebase Firestore database layer for Report Manager (Phase 3).

Provides secure, owner-validated storage for encrypted report records.
This module is independent of Telegram handlers and does not expose secrets.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Mapping

import firebase_admin
from firebase_admin import credentials, firestore
from google.api_core import exceptions as google_exceptions

from config import ConfigError, Settings, get_settings, validate_database_config
from encryption import decrypt_data, encrypt_data, validate_encryption_key

logger = logging.getLogger(__name__)

REPORTS_COLLECTION = "reports"
USERS_COLLECTION = "users"
DEFAULT_FIREBASE_APP_NAME = "report-manager"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class DatabaseError(RuntimeError):
    """Base safe error for database operations."""


class DatabaseConfigError(DatabaseError):
    """Raised when Firebase/database configuration is missing or invalid."""


class DatabaseAuthorizationError(DatabaseError):
    """Raised when an operation is not authorized for the configured owner."""


class DatabaseNotFoundError(DatabaseError):
    """Raised when a requested record does not exist."""


class DatabaseOperationError(DatabaseError):
    """Raised when a Firestore operation fails safely."""


@dataclass(frozen=True)
class ReportRecord:
    """Decrypted report record returned by the database layer.

    `content` keeps the decrypted plaintext payload for backward compatibility.
    Phase 4+ daily reports store a JSON payload containing structured activities.
    """

    report_id: str
    owner_id: int
    report_date: str
    content: str
    created_at: Any
    updated_at: Any
    encryption_version: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "owner_id": self.owner_id,
            "report_date": self.report_date,
            "content": self.content,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "encryption_version": self.encryption_version,
        }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_report_date(report_date: str | date) -> str:
    """Validate and normalize a report date to YYYY-MM-DD."""

    if isinstance(report_date, date) and not isinstance(report_date, datetime):
        return report_date.isoformat()

    if not isinstance(report_date, str):
        raise DatabaseError("report_date must be a YYYY-MM-DD string.")

    value = report_date.strip()
    if not _DATE_RE.fullmatch(value):
        raise DatabaseError("report_date must be in YYYY-MM-DD format.")

    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise DatabaseError("report_date must be a valid calendar date.") from exc

    return parsed.isoformat()


def _validate_owner_id(owner_id: int) -> int:
    if isinstance(owner_id, bool) or not isinstance(owner_id, int):
        raise DatabaseError("owner_id must be an integer.")
    if owner_id <= 0:
        raise DatabaseError("owner_id must be a positive integer.")
    return owner_id


def _normalize_report_id(report_id: str | None, report_date: str) -> str:
    if report_id is None:
        return report_date
    if not isinstance(report_id, str) or not report_id.strip():
        raise DatabaseError("report_id must be a non-empty string when provided.")

    value = report_id.strip()
    # Keep IDs path-safe and deterministic-friendly.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise DatabaseError("report_id contains unsupported characters.")
    return value


MAX_ACTIVITY_LENGTH = 1000
MAX_ACTIVITIES_PER_DAY = 50
MAX_CONTENT_LENGTH = 20000


def _validate_content(content: str) -> str:
    if not isinstance(content, str):
        raise DatabaseError("content must be a string.")
    if not content.strip():
        raise DatabaseError("content must not be empty.")
    if len(content) > MAX_CONTENT_LENGTH:
        raise DatabaseError("content is too large.")
    return content


def _validate_activity_text(text: str) -> str:
    if not isinstance(text, str):
        raise DatabaseError("Activity text must be a string.")
    cleaned = text.strip()
    if not cleaned:
        raise DatabaseError("Activity text must not be empty.")
    if len(cleaned) > MAX_ACTIVITY_LENGTH:
        raise DatabaseError("Activity text is too long.")
    return cleaned


def _normalize_activities_input(activities: list[str] | tuple[str, ...]) -> list[str]:
    if not isinstance(activities, (list, tuple)):
        raise DatabaseError("Activities must be a list of text entries.")
    cleaned = [_validate_activity_text(item) for item in activities]
    if not cleaned:
        raise DatabaseError("At least one activity is required.")
    if len(cleaned) > MAX_ACTIVITIES_PER_DAY:
        raise DatabaseError("Too many activities were provided.")
    return cleaned


def _make_activity_entry(text: str, *, now: datetime, entry_id: str | None = None) -> dict[str, Any]:
    return {
        "id": entry_id or uuid.uuid4().hex,
        "text": _validate_activity_text(text),
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }


def _coerce_activity_entries(decoded_content: str, *, report_date: str, created_at: Any, updated_at: Any) -> list[dict[str, Any]]:
    """Convert stored plaintext payload into structured activity entries.

    Backward compatible with Phase 3 records where `content` was a plain string.
    """
    created_iso = created_at.isoformat() if isinstance(created_at, datetime) else _utc_now().isoformat()
    updated_iso = updated_at.isoformat() if isinstance(updated_at, datetime) else created_iso

    try:
        payload = json.loads(decoded_content)
    except Exception:
        payload = None

    if isinstance(payload, dict) and isinstance(payload.get("activities"), list):
        entries: list[dict[str, Any]] = []
        for idx, item in enumerate(payload["activities"], start=1):
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            entry_id = item.get("id")
            if not isinstance(entry_id, str) or not entry_id.strip():
                entry_id = f"legacy-{report_date}-{idx}"
            item_created = item.get("created_at") if isinstance(item.get("created_at"), str) else created_iso
            item_updated = item.get("updated_at") if isinstance(item.get("updated_at"), str) else item_created
            entries.append(
                {
                    "id": entry_id.strip(),
                    "text": text.strip(),
                    "created_at": item_created,
                    "updated_at": item_updated,
                }
            )
        if entries:
            return entries

    # Legacy Phase 3 format: plaintext content string.
    legacy_text = decoded_content.strip()
    if not legacy_text:
        return []
    return [
        {
            "id": f"legacy-{report_date}-1",
            "text": legacy_text,
            "created_at": created_iso,
            "updated_at": updated_iso,
        }
    ]


def _serialize_activity_payload(report_date: str, activities: list[dict[str, Any]]) -> str:
    payload = {
        "schema_version": 2,
        "report_date": report_date,
        "activities": activities,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _require_authorized_owner(owner_id: int, settings: Settings) -> int:
    """Ensure the requested owner matches the configured owner."""

    validated_owner = _validate_owner_id(owner_id)
    configured_owner = settings.owner_telegram_id
    if configured_owner is None:
        raise DatabaseConfigError("OWNER_TELEGRAM_ID is not configured.")
    if validated_owner != configured_owner:
        # Do not reveal whether any other owner data exists.
        raise DatabaseAuthorizationError("Access denied.")
    return validated_owner


def _aad_for_report(*, owner_id: int, report_id: str, version: str) -> str:
    # Binds ciphertext to owner and report identity.
    return f"report:{version}|owner:{owner_id}|report_id:{report_id}"


def _looks_like_json_object(value: str) -> bool:
    return value.lstrip().startswith("{")


def _load_service_account_info(raw_value: str) -> dict[str, Any]:
    """Load and validate service-account JSON from env value.

    Supports either a JSON object string or a path to a local JSON file.
    The raw credential value/contents are never included in errors.
    """

    if not isinstance(raw_value, str) or not raw_value.strip():
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT is required.")

    raw = raw_value.strip()
    try:
        if _looks_like_json_object(raw):
            data = json.loads(raw)
        else:
            # Treat as local file path.
            with open(raw, "r", encoding="utf-8") as fh:
                data = json.load(fh)
    except FileNotFoundError as exc:
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT file was not found.") from exc
    except PermissionError as exc:
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT file is not readable.") from exc
    except json.JSONDecodeError as exc:
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT must be valid JSON.") from exc
    except OSError as exc:
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT could not be read.") from exc

    if not isinstance(data, dict):
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT JSON must be an object.")

    required_fields = ("type", "project_id", "private_key", "client_email", "token_uri")
    missing = [field for field in required_fields if not isinstance(data.get(field), str) or not data.get(field).strip()]
    if missing:
        raise DatabaseConfigError(
            "FIREBASE_SERVICE_ACCOUNT JSON is missing required fields: " + ", ".join(missing)
        )

    if data.get("type") != "service_account":
        raise DatabaseConfigError("FIREBASE_SERVICE_ACCOUNT must be a service_account credential.")

    return data


def initialize_firebase(settings: Settings | None = None, *, app_name: str = DEFAULT_FIREBASE_APP_NAME) -> firebase_admin.App:
    """Initialize Firebase Admin SDK using secure env config.

    Reuses an existing app instance when already initialized.
    """

    try:
        resolved = validate_database_config(settings)
    except ConfigError as exc:
        raise DatabaseConfigError(str(exc)) from exc

    # Validate encryption key early for database operations that depend on it.
    try:
        validate_encryption_key(resolved.encryption_key or "")
    except Exception as exc:
        raise DatabaseConfigError("ENCRYPTION_KEY is missing or invalid.") from exc

    try:
        return firebase_admin.get_app(app_name)
    except ValueError:
        pass

    service_account_info = _load_service_account_info(resolved.firebase_service_account or "")

    try:
        cred = credentials.Certificate(service_account_info)
        return firebase_admin.initialize_app(cred, name=app_name)
    except ValueError as exc:
        # Includes invalid cert structure and duplicate app name races.
        try:
            return firebase_admin.get_app(app_name)
        except ValueError:
            raise DatabaseConfigError("Firebase credentials are invalid.") from exc
    except Exception as exc:
        raise DatabaseConfigError("Firebase could not be initialized.") from exc


def get_firestore_client(settings: Settings | None = None, *, app_name: str = DEFAULT_FIREBASE_APP_NAME):
    """Return a Firestore client for the initialized Firebase app."""

    app = initialize_firebase(settings, app_name=app_name)
    try:
        return firestore.client(app=app)
    except Exception as exc:
        raise DatabaseOperationError("Firestore client could not be created.") from exc


def _reports_collection(client, owner_id: int):
    return client.collection(USERS_COLLECTION).document(str(owner_id)).collection(REPORTS_COLLECTION)


def _serialize_report_for_storage(
    *,
    owner_id: int,
    report_id: str,
    report_date: str,
    content: str,
    settings: Settings,
    created_at: Any,
    updated_at: Any,
) -> dict[str, Any]:
    try:
        encrypted = encrypt_data(
            content,
            settings.encryption_key or "",
            aad=_aad_for_report(owner_id=owner_id, report_id=report_id, version="v1"),
        )
    except Exception as exc:
        raise DatabaseError("Report content could not be encrypted.") from exc

    return {
        "report_id": report_id,
        "owner_id": owner_id,
        "report_date": report_date,
        "encrypted_content": encrypted.ciphertext_b64,
        "encryption_nonce": encrypted.nonce_b64,
        "encryption_version": encrypted.version,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _save_encrypted_payload(
    *,
    settings: Settings,
    client,
    owner_id: int,
    report_date: str | date,
    report_id: str | None,
    content: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)
    validated_content = _validate_content(content)

    db = client or get_firestore_client(resolved)
    doc_ref = _reports_collection(db, authorized_owner).document(normalized_report_id)

    timestamp = now or _utc_now()
    if timestamp.tzinfo is None:
        raise DatabaseError("Timestamp must be timezone-aware.")

    try:
        existing = doc_ref.get()
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning("Firestore read failed during save (code=%s).", getattr(exc, "code", "unknown"))
        raise DatabaseOperationError("The report could not be saved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("The report could not be saved due to a database error.") from exc

    created_at = timestamp
    if getattr(existing, "exists", False):
        existing_data = existing.to_dict() or {}
        if existing_data.get("created_at") is not None:
            created_at = existing_data["created_at"]

    payload = _serialize_report_for_storage(
        owner_id=authorized_owner,
        report_id=normalized_report_id,
        report_date=normalized_date,
        content=validated_content,
        settings=resolved,
        created_at=created_at,
        updated_at=timestamp,
    )

    try:
        doc_ref.set(payload)
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning("Firestore write failed during save (code=%s).", getattr(exc, "code", "unknown"))
        raise DatabaseOperationError("The report could not be saved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("The report could not be saved due to a database error.") from exc

    return {
        "report_id": normalized_report_id,
        "owner_id": authorized_owner,
        "report_date": normalized_date,
        "created_at": created_at,
        "updated_at": timestamp,
        "encryption_version": payload["encryption_version"],
    }


def save_report(
    owner_id: int,
    report_date: str | date,
    content: str,
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Encrypt and store a report for the configured owner.

    Uses a deterministic document ID (report_id/report_date) to avoid accidental
    duplicate records when the same save is retried.
    """

    resolved = validate_database_config(settings)
    return _save_encrypted_payload(
        settings=resolved,
        client=client,
        owner_id=owner_id,
        report_date=report_date,
        report_id=report_id,
        content=content,
        now=now,
    )


def _decode_report_document(
    data: Mapping[str, Any],
    *,
    owner_id: int,
    settings: Settings,
    expected_report_id: str | None = None,
) -> ReportRecord:
    stored_owner = data.get("owner_id")
    stored_report_id = data.get("report_id")
    stored_date = data.get("report_date")
    encrypted_content = data.get("encrypted_content")
    nonce = data.get("encryption_nonce")
    version = data.get("encryption_version")

    if stored_owner != owner_id:
        raise DatabaseAuthorizationError("Access denied.")

    if not isinstance(stored_report_id, str) or not stored_report_id:
        raise DatabaseOperationError("Stored report record is invalid.")
    if expected_report_id is not None and stored_report_id != expected_report_id:
        raise DatabaseOperationError("Stored report record is invalid.")

    if not isinstance(stored_date, str):
        raise DatabaseOperationError("Stored report record is invalid.")

    normalized_date = _normalize_report_date(stored_date)
    if stored_report_id != normalized_date and expected_report_id is None:
        # Allow non-date IDs only when explicitly expected by caller.
        pass

    if not isinstance(encrypted_content, str) or not isinstance(nonce, str) or not isinstance(version, str):
        raise DatabaseOperationError("Stored report record is invalid.")

    try:
        plaintext = decrypt_data(
            encrypted_content,
            settings.encryption_key or "",
            nonce_b64=nonce,
            aad=_aad_for_report(owner_id=owner_id, report_id=stored_report_id, version=version),
            version=version,
        )
    except Exception as exc:
        raise DatabaseOperationError("The report could not be decrypted.") from exc

    return ReportRecord(
        report_id=stored_report_id,
        owner_id=owner_id,
        report_date=normalized_date,
        content=plaintext,
        created_at=data.get("created_at"),
        updated_at=data.get("updated_at"),
        encryption_version=version,
    )


def _decode_report_activities(
    data: Mapping[str, Any],
    *,
    owner_id: int,
    settings: Settings,
    expected_report_id: str | None = None,
) -> dict[str, Any]:
    record = _decode_report_document(
        data,
        owner_id=owner_id,
        settings=settings,
        expected_report_id=expected_report_id,
    )
    activities = _coerce_activity_entries(
        record.content,
        report_date=record.report_date,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )
    return {
        "report_id": record.report_id,
        "owner_id": record.owner_id,
        "report_date": record.report_date,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "encryption_version": record.encryption_version,
        "activities": activities,
    }


def get_report(
    owner_id: int,
    report_date: str | date,
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
) -> ReportRecord | None:
    """Retrieve and decrypt a single report for the configured owner."""

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)

    db = client or get_firestore_client(resolved)
    doc_ref = _reports_collection(db, authorized_owner).document(normalized_report_id)

    try:
        snapshot = doc_ref.get()
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning("Firestore read failed during get_report (code=%s).", getattr(exc, "code", "unknown"))
        raise DatabaseOperationError("The report could not be retrieved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("The report could not be retrieved due to a database error.") from exc

    if not getattr(snapshot, "exists", False):
        return None

    data = snapshot.to_dict() or {}
    return _decode_report_document(
        data,
        owner_id=authorized_owner,
        settings=resolved,
        expected_report_id=normalized_report_id,
    )


def get_reports_by_date_range(
    owner_id: int,
    start_date: str | date,
    end_date: str | date,
    *,
    settings: Settings | None = None,
    client=None,
) -> list[ReportRecord]:
    """Retrieve and decrypt reports in an inclusive date range for the owner."""

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    start = _normalize_report_date(start_date)
    end = _normalize_report_date(end_date)
    if start > end:
        raise DatabaseError("start_date must be on or before end_date.")

    db = client or get_firestore_client(resolved)
    collection = _reports_collection(db, authorized_owner)

    try:
        query = (
            collection
            .where("report_date", ">=", start)
            .where("report_date", "<=", end)
            .order_by("report_date")
        )
        snapshots = list(query.stream())
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning("Firestore query failed during get_reports_by_date_range (code=%s).", getattr(exc, "code", "unknown"))
        raise DatabaseOperationError("Reports could not be retrieved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("Reports could not be retrieved due to a database error.") from exc

    records: list[ReportRecord] = []
    for snapshot in snapshots:
        data = snapshot.to_dict() or {}
        records.append(_decode_report_document(data, owner_id=authorized_owner, settings=resolved))

    return records


def delete_report(
    owner_id: int,
    report_date: str | date,
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
) -> bool:
    """Delete a report for the configured owner.

    Returns True if a document existed and was deleted, False if it did not exist.
    """

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)

    db = client or get_firestore_client(resolved)
    doc_ref = _reports_collection(db, authorized_owner).document(normalized_report_id)

    try:
        snapshot = doc_ref.get()
        if not getattr(snapshot, "exists", False):
            return False

        data = snapshot.to_dict() or {}
        if data.get("owner_id") != authorized_owner:
            raise DatabaseAuthorizationError("Access denied.")

        doc_ref.delete()
        return True
    except DatabaseAuthorizationError:
        raise
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning("Firestore delete failed during delete_report (code=%s).", getattr(exc, "code", "unknown"))
        raise DatabaseOperationError("The report could not be deleted due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("The report could not be deleted due to a database error.") from exc


def get_report_activities(
    owner_id: int,
    report_date: str | date,
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
) -> dict[str, Any] | None:
    """Return decrypted structured report activities for one date."""

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)
    db = client or get_firestore_client(resolved)
    doc_ref = _reports_collection(db, authorized_owner).document(normalized_report_id)

    try:
        snapshot = doc_ref.get()
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning(
            "Firestore read failed during get_report_activities (code=%s).",
            getattr(exc, "code", "unknown"),
        )
        raise DatabaseOperationError("The report could not be retrieved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("The report could not be retrieved due to a database error.") from exc

    if not getattr(snapshot, "exists", False):
        return None

    data = snapshot.to_dict() or {}
    return _decode_report_activities(
        data,
        owner_id=authorized_owner,
        settings=resolved,
        expected_report_id=normalized_report_id,
    )


def get_report_activities_by_date_range(
    owner_id: int,
    start_date: str | date,
    end_date: str | date,
    *,
    settings: Settings | None = None,
    client=None,
) -> list[dict[str, Any]]:
    """Return decrypted structured report activities for an inclusive date range.

    Results are ordered by report_date ascending. Empty/missing dates are omitted.
    """

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    start = _normalize_report_date(start_date)
    end = _normalize_report_date(end_date)
    if start > end:
        raise DatabaseError("start_date must be on or before end_date.")

    db = client or get_firestore_client(resolved)
    collection = _reports_collection(db, authorized_owner)

    try:
        query = (
            collection
            .where("report_date", ">=", start)
            .where("report_date", "<=", end)
            .order_by("report_date")
        )
        snapshots = list(query.stream())
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning(
            "Firestore query failed during get_report_activities_by_date_range (code=%s).",
            getattr(exc, "code", "unknown"),
        )
        raise DatabaseOperationError("Reports could not be retrieved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("Reports could not be retrieved due to a database error.") from exc

    records: list[dict[str, Any]] = []
    for snapshot in snapshots:
        data = snapshot.to_dict() or {}
        record = _decode_report_activities(data, owner_id=authorized_owner, settings=resolved)
        activities = record.get("activities") or []
        if activities:
            records.append(record)

    records.sort(key=lambda item: str(item.get("report_date", "")))
    return records


def get_all_report_activities(
    owner_id: int,
    *,
    settings: Settings | None = None,
    client=None,
    page_size: int = 200,
) -> list[dict[str, Any]]:
    """Return all decrypted structured report activity records for the owner.

    Uses paginated reads to avoid silently omitting records. Results are ordered
    by report_date ascending. Days with no activities are omitted.
    """

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    db = client or get_firestore_client(resolved)
    collection = _reports_collection(db, authorized_owner)

    if not isinstance(page_size, int) or page_size < 1 or page_size > 500:
        raise DatabaseError("Invalid page size.")

    records: list[dict[str, Any]] = []
    last_doc = None

    while True:
        try:
            query = collection.order_by("report_date").limit(page_size)
            if last_doc is not None:
                query = query.start_after(last_doc)
            snapshots = list(query.stream())
        except google_exceptions.GoogleAPICallError as exc:
            logger.warning(
                "Firestore query failed during get_all_report_activities (code=%s).",
                getattr(exc, "code", "unknown"),
            )
            raise DatabaseOperationError("Reports could not be retrieved due to a database error.") from exc
        except Exception as exc:
            raise DatabaseOperationError("Reports could not be retrieved due to a database error.") from exc

        if not snapshots:
            break

        for snapshot in snapshots:
            data = snapshot.to_dict() or {}
            record = _decode_report_activities(data, owner_id=authorized_owner, settings=resolved)
            if record.get("activities"):
                records.append(record)
            last_doc = snapshot

        if len(snapshots) < page_size:
            break

    records.sort(key=lambda item: str(item.get("report_date", "")))
    return records


def get_all_report_documents_for_backup(
    owner_id: int,
    *,
    settings: Settings | None = None,
    client=None,
    page_size: int = 200,
) -> list[dict[str, Any]]:
    """Return raw encrypted report documents for owner backup (no decryption).

    Includes only owner-validated records and fields required to restore using the
    existing encryption key and schema. Never includes credentials or secrets.
    """

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    db = client or get_firestore_client(resolved)
    collection = _reports_collection(db, authorized_owner)

    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1 or page_size > 500:
        raise DatabaseError("Invalid page size.")

    docs: list[dict[str, Any]] = []
    last_doc = None
    allowed_fields = {
        "report_id",
        "owner_id",
        "report_date",
        "encrypted_content",
        "encryption_nonce",
        "encryption_version",
        "created_at",
        "updated_at",
    }

    while True:
        try:
            query = collection.order_by("report_date").limit(page_size)
            if last_doc is not None:
                query = query.start_after(last_doc)
            snapshots = list(query.stream())
        except google_exceptions.GoogleAPICallError as exc:
            logger.warning(
                "Firestore query failed during get_all_report_documents_for_backup (code=%s).",
                getattr(exc, "code", "unknown"),
            )
            raise DatabaseOperationError("Backup data could not be retrieved due to a database error.") from exc
        except Exception as exc:
            raise DatabaseOperationError("Backup data could not be retrieved due to a database error.") from exc

        if not snapshots:
            break

        for snapshot in snapshots:
            data = snapshot.to_dict() or {}
            if data.get("owner_id") != authorized_owner:
                raise DatabaseAuthorizationError("Access denied.")
            if "content" in data or "activities" in data:
                raise DatabaseOperationError("Stored report record is invalid for backup.")
            filtered = {k: data.get(k) for k in allowed_fields if k in data}
            # Basic integrity check for required encrypted backup fields.
            required = {
                "report_id",
                "owner_id",
                "report_date",
                "encrypted_content",
                "encryption_nonce",
                "encryption_version",
            }
            missing = [k for k in required if not filtered.get(k) and filtered.get(k) != 0]
            if missing:
                raise DatabaseOperationError("Stored report record is invalid for backup.")
            docs.append(filtered)
            last_doc = snapshot

        if len(snapshots) < page_size:
            break

    docs.sort(key=lambda item: str(item.get("report_date", "")))
    return docs


def save_daily_activities(
    owner_id: int,
    report_date: str | date,
    activities: list[str] | tuple[str, ...],
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append one or more activities to a daily report (creates if missing)."""

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)
    cleaned = _normalize_activities_input(activities)
    timestamp = now or _utc_now()
    if timestamp.tzinfo is None:
        raise DatabaseError("Timestamp must be timezone-aware.")

    db = client or get_firestore_client(resolved)
    doc_ref = _reports_collection(db, authorized_owner).document(normalized_report_id)

    try:
        snapshot = doc_ref.get()
    except google_exceptions.GoogleAPICallError as exc:
        logger.warning(
            "Firestore read failed during save_daily_activities (code=%s).",
            getattr(exc, "code", "unknown"),
        )
        raise DatabaseOperationError("The report could not be saved due to a database error.") from exc
    except Exception as exc:
        raise DatabaseOperationError("The report could not be saved due to a database error.") from exc

    created_at = timestamp
    existing_entries: list[dict[str, Any]] = []
    if getattr(snapshot, "exists", False):
        data = snapshot.to_dict() or {}
        if data.get("created_at") is not None:
            created_at = data["created_at"]
        decoded = _decode_report_activities(
            data,
            owner_id=authorized_owner,
            settings=resolved,
            expected_report_id=normalized_report_id,
        )
        existing_entries = list(decoded.get("activities", []))

    if len(existing_entries) + len(cleaned) > MAX_ACTIVITIES_PER_DAY:
        raise DatabaseError("Daily activity limit would be exceeded.")

    new_entries = [_make_activity_entry(text, now=timestamp) for text in cleaned]
    all_entries = existing_entries + new_entries
    content = _serialize_activity_payload(normalized_date, all_entries)

    saved = _save_encrypted_payload(
        settings=resolved,
        client=db,
        owner_id=authorized_owner,
        report_date=normalized_date,
        report_id=normalized_report_id,
        content=content,
        now=timestamp,
    )
    saved["activities_added"] = len(new_entries)
    saved["total_activities"] = len(all_entries)
    return saved


def update_daily_activity(
    owner_id: int,
    report_date: str | date,
    activity_index: int,
    new_text: str,
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Update one activity by 1-based index for a specific date."""

    if isinstance(activity_index, bool) or not isinstance(activity_index, int) or activity_index < 1:
        raise DatabaseError("Activity number must be a positive integer.")

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)
    cleaned_text = _validate_activity_text(new_text)
    timestamp = now or _utc_now()
    if timestamp.tzinfo is None:
        raise DatabaseError("Timestamp must be timezone-aware.")

    db = client or get_firestore_client(resolved)
    report = get_report_activities(
        authorized_owner,
        normalized_date,
        settings=resolved,
        client=db,
        report_id=normalized_report_id,
    )
    if report is None:
        raise DatabaseNotFoundError("No report was found for the selected date.")

    entries = list(report.get("activities", []))
    if activity_index > len(entries):
        raise DatabaseError("Activity number is out of range.")

    target = dict(entries[activity_index - 1])
    target["text"] = cleaned_text
    target["updated_at"] = timestamp.isoformat()
    if not isinstance(target.get("created_at"), str):
        target["created_at"] = timestamp.isoformat()
    if not isinstance(target.get("id"), str) or not str(target.get("id")).strip():
        target["id"] = uuid.uuid4().hex
    entries[activity_index - 1] = target

    saved = _save_encrypted_payload(
        settings=resolved,
        client=db,
        owner_id=authorized_owner,
        report_date=normalized_date,
        report_id=normalized_report_id,
        content=_serialize_activity_payload(normalized_date, entries),
        now=timestamp,
    )
    saved["activity_index"] = activity_index
    saved["total_activities"] = len(entries)
    return saved


def delete_daily_activity(
    owner_id: int,
    report_date: str | date,
    activity_index: int,
    *,
    settings: Settings | None = None,
    client=None,
    report_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete one activity by 1-based index for a specific date."""

    if isinstance(activity_index, bool) or not isinstance(activity_index, int) or activity_index < 1:
        raise DatabaseError("Activity number must be a positive integer.")

    resolved = validate_database_config(settings)
    authorized_owner = _require_authorized_owner(owner_id, resolved)
    normalized_date = _normalize_report_date(report_date)
    normalized_report_id = _normalize_report_id(report_id, normalized_date)
    timestamp = now or _utc_now()
    if timestamp.tzinfo is None:
        raise DatabaseError("Timestamp must be timezone-aware.")

    db = client or get_firestore_client(resolved)
    report = get_report_activities(
        authorized_owner,
        normalized_date,
        settings=resolved,
        client=db,
        report_id=normalized_report_id,
    )
    if report is None:
        raise DatabaseNotFoundError("No report was found for the selected date.")

    entries = list(report.get("activities", []))
    if activity_index > len(entries):
        raise DatabaseError("Activity number is out of range.")

    del entries[activity_index - 1]

    if not entries:
        deleted = delete_report(
            authorized_owner,
            normalized_date,
            settings=resolved,
            client=db,
            report_id=normalized_report_id,
        )
        return {
            "report_id": normalized_report_id,
            "owner_id": authorized_owner,
            "report_date": normalized_date,
            "deleted_report": bool(deleted),
            "total_activities": 0,
            "activity_index": activity_index,
        }

    saved = _save_encrypted_payload(
        settings=resolved,
        client=db,
        owner_id=authorized_owner,
        report_date=normalized_date,
        report_id=normalized_report_id,
        content=_serialize_activity_payload(normalized_date, entries),
        now=timestamp,
    )
    saved["deleted_report"] = False
    saved["total_activities"] = len(entries)
    saved["activity_index"] = activity_index
    return saved
