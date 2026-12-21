"""Monthly and yearly JSON export for Report Manager (Phase 7).

Builds valid UTF-8 JSON from decrypted records retrieved through the existing
owner-validated database layer. This module does not access Telegram.
"""

from __future__ import annotations

import calendar
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Iterable, Mapping, Sequence

MAX_EXPORT_BYTES = 20 * 1024 * 1024
MIN_EXPORT_YEAR = 1900
MAX_EXPORT_YEAR = 2100

_MONTHS_BY_NAME = {name.lower(): (idx, name) for idx, name in enumerate(calendar.month_name) if name}


class ExportRequestError(ValueError):
    """Raised when an export request is invalid."""


class ExportEmptyError(ExportRequestError):
    """Raised when the selected period has no stored activities."""


@dataclass(frozen=True)
class ExportRequest:
    export_type: str  # monthly|yearly
    year: int
    month: int | None
    month_name: str | None
    start_date: str
    end_date: str
    filename: str

    @property
    def period(self) -> dict[str, Any]:
        if self.export_type == "monthly":
            return {"month": self.month_name, "year": self.year}
        return {"year": self.year}


def _parse_year(value: str) -> int:
    raw = (value or "").strip()
    if not re.fullmatch(r"\d{4}", raw):
        raise ExportRequestError("Invalid year. Please use a four-digit year (example: 2026).")
    year = int(raw)
    if not MIN_EXPORT_YEAR <= year <= MAX_EXPORT_YEAR:
        raise ExportRequestError(
            f"Invalid year. Please use a year between {MIN_EXPORT_YEAR} and {MAX_EXPORT_YEAR}."
        )
    return year


def parse_export_request(args: Sequence[str]) -> ExportRequest:
    """Parse ``/rpexport`` arguments.

    Supported forms:
      - ``2026`` (yearly)
      - ``may 2026`` (monthly; month names are case-insensitive)
    """
    cleaned = [str(a).strip() for a in (args or []) if str(a).strip()]
    if len(cleaned) == 1:
        year = _parse_year(cleaned[0])
        start = date(year, 1, 1)
        end = date(year, 12, 31)
        return ExportRequest(
            export_type="yearly",
            year=year,
            month=None,
            month_name=None,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            filename=f"report-manager-{year}.json",
        )

    if len(cleaned) == 2:
        month_info = _MONTHS_BY_NAME.get(cleaned[0].lower())
        if month_info is None:
            raise ExportRequestError(
                "Invalid month name. Please use a full English month name (example: may 2026)."
            )
        month, month_name = month_info
        year = _parse_year(cleaned[1])
        start = date(year, month, 1)
        if month == 12:
            end = date(year + 1, 1, 1) - timedelta(days=1)
        else:
            end = date(year, month + 1, 1) - timedelta(days=1)
        return ExportRequest(
            export_type="monthly",
            year=year,
            month=month,
            month_name=month_name,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            filename=f"report-manager-{month_name.lower()}-{year}.json",
        )

    raise ExportRequestError(
        "Usage: /rpexport may 2026 (monthly) or /rpexport 2026 (yearly)."
    )


def safe_filename(filename: str) -> str:
    """Return a path-safe, descriptive filename with no traversal characters."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (filename or "").strip())
    cleaned = cleaned.strip("-.") or "export.json"
    return cleaned[:100]


def build_export_payload(
    owner_id: int,
    request: ExportRequest,
    records: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build a structured JSON-serializable export payload from decrypted records."""
    export_days: list[dict[str, Any]] = []
    total_activities = 0

    ordered = sorted(records, key=lambda record: str(record.get("report_date") or ""))
    for record in ordered:
        report_date = str(record.get("report_date") or "")
        activities_raw = record.get("activities") or []
        if not report_date or not isinstance(activities_raw, list):
            continue

        activities: list[dict[str, Any]] = []
        for item in activities_raw:
            if isinstance(item, Mapping):
                text = item.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                activity: dict[str, Any] = {"text": text}
                activity_id = item.get("id")
                if isinstance(activity_id, str) and activity_id:
                    activity["id"] = activity_id
                created_at = item.get("created_at")
                updated_at = item.get("updated_at")
                if isinstance(created_at, str) and created_at:
                    activity["created_at"] = created_at
                if isinstance(updated_at, str) and updated_at:
                    activity["updated_at"] = updated_at
            else:
                text = str(item)
                if not text.strip():
                    continue
                activity = {"text": text}
            activities.append(activity)

        if not activities:
            continue
        export_days.append({"date": report_date, "activities": activities})
        total_activities += len(activities)

    if not export_days:
        label = f"{request.month_name} {request.year}" if request.month_name else str(request.year)
        raise ExportEmptyError(f"No activities recorded for {label}.")

    return {
        "application": "Report Manager",
        "export_type": request.export_type,
        "period": request.period,
        "owner_id": str(owner_id),
        "total_days": len(export_days),
        "total_activities": total_activities,
        "records": export_days,
    }


def serialize_export(payload: Mapping[str, Any]) -> str:
    """Serialize and validate export JSON before it is sent to Telegram."""
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ExportRequestError("Export data could not be validated.") from exc
    if not isinstance(parsed, dict) or len(text.encode("utf-8")) > MAX_EXPORT_BYTES:
        raise ExportRequestError("Export is too large to send safely. Please use a smaller period.")
    return text
