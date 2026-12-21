"""Encrypted backup creation and validation for Report Manager (Phase 7).

Backups contain only the owner's raw encrypted Firestore documents plus the
metadata needed for restoration with the same ENCRYPTION_KEY. No plaintext
activities, credentials, tokens, or encryption keys are ever written.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

BACKUP_FORMAT = "report-manager-encrypted-backup"
BACKUP_VERSION = 1
MAX_BACKUP_BYTES = 20 * 1024 * 1024

REQUIRED_DOCUMENT_FIELDS = (
    "report_id",
    "owner_id",
    "report_date",
    "encrypted_content",
    "encryption_nonce",
    "encryption_version",
)
OPTIONAL_DOCUMENT_FIELDS = ("created_at", "updated_at")
ALLOWED_DOCUMENT_FIELDS = REQUIRED_DOCUMENT_FIELDS + OPTIONAL_DOCUMENT_FIELDS

# These must never appear anywhere in a backup file (field names are checked).
FORBIDDEN_FIELD_NAMES = frozenset(
    {
        "content",
        "activities",
        "plaintext",
        "api_key",
        "gemini_api_key",
        "private_key",
        "service_account",
        "firebase_service_account",
        "telegram_token",
        "token",
        "encryption_key",
        "env",
        "dotenv",
        "prompt",
        "summary",
    }
)


class BackupError(RuntimeError):
    """Base safe error for backup operations."""


class BackupEmptyError(BackupError):
    """Raised when there are no owner records to back up."""


class BackupIntegrityError(BackupError):
    """Raised when a backup payload is invalid or fails integrity validation."""


def _normalize_metadata(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _canonical_records(records: Sequence[Mapping[str, Any]]) -> str:
    ordered = sorted(records, key=lambda item: (str(item.get("report_date", "")), str(item.get("report_id", ""))))
    normalized = [
        {str(key): _normalize_metadata(value) for key, value in record.items()}
        for record in ordered
    ]
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def records_digest(records: Sequence[Mapping[str, Any]]) -> str:
    """Compute a deterministic SHA-256 digest of the backup records."""
    return hashlib.sha256(_canonical_records(records).encode("utf-8")).hexdigest()


def _reject_forbidden_keys(value: Any) -> None:
    if isinstance(value, Mapping):
        for key in value:
            normalized = str(key).lower()
            if normalized in FORBIDDEN_FIELD_NAMES:
                raise BackupIntegrityError("Backup contains a forbidden field.")
            _reject_forbidden_keys(value[key])
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_forbidden_keys(item)


def validate_backup_payload(payload: Any, *, expected_owner_id: int | None = None) -> bool:
    """Validate backup format, version, ownership, fields, and integrity."""
    try:
        if not isinstance(payload, Mapping):
            raise BackupIntegrityError("Backup payload is invalid.")
        if payload.get("format") != BACKUP_FORMAT:
            raise BackupIntegrityError("Backup format is unsupported.")
        if payload.get("version") != BACKUP_VERSION:
            raise BackupIntegrityError("Backup version is unsupported.")

        owner_id = str(payload.get("owner_id") or "")
        if not owner_id:
            raise BackupIntegrityError("Backup owner is missing.")
        if expected_owner_id is not None and owner_id != str(expected_owner_id):
            raise BackupIntegrityError("Backup owner does not match.")

        records = payload.get("records")
        if not isinstance(records, list) or not records:
            raise BackupIntegrityError("Backup contains no records.")
        if payload.get("record_count") != len(records):
            raise BackupIntegrityError("Backup record count is invalid.")

        for record in records:
            if not isinstance(record, Mapping):
                raise BackupIntegrityError("Backup record is invalid.")
            for field in REQUIRED_DOCUMENT_FIELDS:
                value = record.get(field)
                if value in (None, ""):
                    raise BackupIntegrityError("Backup record is missing required metadata.")
            if str(record.get("owner_id")) != str(payload.get("owner_id")):
                raise BackupIntegrityError("Backup record owner does not match.")
            if any(field not in ALLOWED_DOCUMENT_FIELDS for field in record):
                raise BackupIntegrityError("Backup record contains unsupported metadata.")

        _reject_forbidden_keys(payload)

        integrity = payload.get("integrity")
        if not isinstance(integrity, Mapping) or integrity.get("algorithm") != "sha256":
            raise BackupIntegrityError("Backup integrity metadata is invalid.")
        if integrity.get("records_digest") != records_digest(records):
            raise BackupIntegrityError("Backup integrity check failed.")

        encryption = payload.get("encryption")
        if not isinstance(encryption, Mapping) or encryption.get("algorithm") != "AES-256-GCM":
            raise BackupIntegrityError("Backup encryption metadata is invalid.")
    except BackupIntegrityError:
        raise
    except Exception as exc:
        raise BackupIntegrityError("Backup validation failed.") from exc
    return True


def build_backup_payload(
    owner_id: int,
    documents: Sequence[Mapping[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a validated encrypted backup payload from raw owner documents."""
    if not documents:
        raise BackupEmptyError("No stored records available for backup.")

    cleaned: list[dict[str, Any]] = []
    for document in documents:
        if not isinstance(document, Mapping):
            raise BackupError("Stored record is invalid for backup.")
        if any(str(key).lower() in FORBIDDEN_FIELD_NAMES for key in document):
            raise BackupError("Stored record contains data that cannot be backed up safely.")
        entry: dict[str, Any] = {}
        for field in ALLOWED_DOCUMENT_FIELDS:
            if field in document:
                value = _normalize_metadata(document[field])
                if value is not None:
                    entry[field] = value
        for field in REQUIRED_DOCUMENT_FIELDS:
            if entry.get(field) in (None, ""):
                raise BackupError("Stored record is missing required metadata for backup.")
        if str(entry.get("owner_id")) != str(owner_id):
            raise BackupError("Stored record does not belong to the authorized owner.")
        cleaned.append(entry)

    cleaned.sort(key=lambda item: (str(item.get("report_date", "")), str(item.get("report_id", ""))))
    timestamp = now or datetime.now(timezone.utc)
    if not isinstance(timestamp, datetime):
        raise BackupError("Backup timestamp is invalid.")

    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "application": "Report Manager",
        "owner_id": str(owner_id),
        "created_at": timestamp.isoformat(),
        "encryption": {
            "algorithm": "AES-256-GCM",
            "key_source": "owner-managed external key (not included)",
        },
        "record_count": len(cleaned),
        "records": cleaned,
        "integrity": {"algorithm": "sha256", "records_digest": records_digest(cleaned)},
    }
    validate_backup_payload(payload, expected_owner_id=owner_id)
    return payload


def parse_backup_payload(text: str, *, expected_owner_id: int | None = None) -> dict[str, Any]:
    """Parse and validate an existing backup file before any restore attempt."""
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise BackupIntegrityError("Backup file is not valid JSON.") from exc
    validate_backup_payload(payload, expected_owner_id=expected_owner_id)
    return payload


def serialize_backup(payload: Mapping[str, Any]) -> str:
    """Serialize and validate backup JSON before it is sent to Telegram."""
    validate_backup_payload(payload)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(text.encode("utf-8")) > MAX_BACKUP_BYTES:
        raise BackupError("Backup is too large to send safely.")
    try:
        json.loads(text)
    except (TypeError, ValueError) as exc:
        raise BackupError("Backup data could not be validated.") from exc
    return text


def backup_filename(iso_date: str) -> str:
    """Return a descriptive, path-safe backup filename."""
    cleaned = re.sub(r"[^0-9-]", "-", (iso_date or "").strip())
    return f"report-manager-backup-{cleaned or 'date-unknown'}.json"
