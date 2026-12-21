"""Report generation for Report Manager (Phase 5).

Builds structured plain-text reports from stored daily activity records.
This module does not call Telegram APIs and does not store generated reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping

from config import get_app_timezone
from database import get_report_activities, get_report_activities_by_date_range

DATE_DISPLAY_FORMAT = "%d-%m-%Y"
DATE_STORAGE_FORMAT = "%Y-%m-%d"
MONTH_DISPLAY_FORMAT = "%m-%Y"


class ReportRequestError(ValueError):
    """Raised when report request inputs are invalid."""


@dataclass(frozen=True)
class ReportRequest:
    kind: str  # daily|weekly|monthly|range
    start_date: str  # YYYY-MM-DD
    end_date: str    # YYYY-MM-DD
    label: str       # human display label for period/date


def format_display_date(iso_date: str) -> str:
    return datetime.strptime(iso_date, DATE_STORAGE_FORMAT).strftime(DATE_DISPLAY_FORMAT)


def parse_display_date(value: str) -> str:
    raw = (value or "").strip()
    try:
        parsed = datetime.strptime(raw, DATE_DISPLAY_FORMAT)
    except ValueError as exc:
        raise ReportRequestError("Invalid date. Please use DD-MM-YYYY with a real calendar date.") from exc
    if parsed.strftime(DATE_DISPLAY_FORMAT) != raw:
        raise ReportRequestError("Invalid date. Please use DD-MM-YYYY with a real calendar date.")
    return parsed.date().isoformat()


def parse_month(value: str) -> tuple[str, str, str]:
    raw = (value or "").strip()
    try:
        parsed = datetime.strptime(raw, MONTH_DISPLAY_FORMAT)
    except ValueError as exc:
        raise ReportRequestError("Invalid month. Please use MM-YYYY (example: 12-2026).") from exc
    if parsed.strftime(MONTH_DISPLAY_FORMAT) != raw:
        raise ReportRequestError("Invalid month. Please use MM-YYYY (example: 12-2026).")
    year = parsed.year
    month = parsed.month
    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    label = start.strftime("%B %Y")
    return start.isoformat(), end.isoformat(), label


def resolve_daily_request(date_str: str) -> ReportRequest:
    iso = parse_display_date(date_str)
    return ReportRequest(kind="daily", start_date=iso, end_date=iso, label=format_display_date(iso))


def resolve_weekly_request(date_str: str) -> ReportRequest:
    iso = parse_display_date(date_str)
    d = date.fromisoformat(iso)
    start = d - timedelta(days=d.weekday())  # Monday
    end = start + timedelta(days=6)           # Sunday
    label = f"{format_display_date(start.isoformat())} to {format_display_date(end.isoformat())}"
    return ReportRequest(kind="weekly", start_date=start.isoformat(), end_date=end.isoformat(), label=label)


def resolve_monthly_request(month_str: str) -> ReportRequest:
    start_iso, end_iso, label = parse_month(month_str)
    return ReportRequest(kind="monthly", start_date=start_iso, end_date=end_iso, label=label)


def resolve_range_request(start_str: str, end_str: str) -> ReportRequest:
    start_iso = parse_display_date(start_str)
    end_iso = parse_display_date(end_str)
    if start_iso > end_iso:
        raise ReportRequestError("Invalid date range. Start date must be on or before end date.")
    label = f"{format_display_date(start_iso)} to {format_display_date(end_iso)}"
    return ReportRequest(kind="range", start_date=start_iso, end_date=end_iso, label=label)


def _normalize_day_record(record: Mapping[str, Any]) -> dict[str, Any] | None:
    report_date = str(record.get("report_date") or "").strip()
    activities_raw = record.get("activities") or []
    activities: list[str] = []
    if isinstance(activities_raw, list):
        for item in activities_raw:
            if isinstance(item, Mapping):
                text = str(item.get("text") or "").strip()
            else:
                text = str(item).strip()
            if text:
                activities.append(text)
    if not report_date or not activities:
        return None
    # Normalize/validate date format; keep only valid ISO dates.
    try:
        date.fromisoformat(report_date)
    except ValueError:
        return None
    return {"report_date": report_date, "activities": activities}


def normalize_day_records(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for record in records:
        item = _normalize_day_record(record)
        if item is not None:
            normalized.append(item)
    normalized.sort(key=lambda x: x["report_date"])
    return normalized


def _report_title(kind: str) -> str:
    return {
        "daily": "DAILY WORK REPORT",
        "weekly": "WEEKLY WORK REPORT",
        "monthly": "MONTHLY WORK REPORT",
        "range": "CUSTOM RANGE WORK REPORT",
    }.get(kind, "WORK REPORT")


def format_report(request: ReportRequest, day_records: Iterable[Mapping[str, Any]]) -> str:
    days = normalize_day_records(day_records)
    total_days = len(days)
    total_activities = sum(len(day["activities"]) for day in days)
    title = _report_title(request.kind)

    lines: list[str] = [title]

    if request.kind == "daily":
        lines.append(f"Date: {request.label}")
        lines.append("")
        if not days:
            lines.append("No activities recorded for this date.")
        else:
            # There should be at most one day for daily requests; render defensively.
            for i, day in enumerate(days):
                if i > 0:
                    lines.append("")
                    lines.append(f"Date: {format_display_date(day['report_date'])}")
                lines.append("Activities:")
                for idx, text in enumerate(day["activities"], start=1):
                    lines.append(f"{idx}. {text}")
    else:
        lines.append(f"Period: {request.label}")
        lines.append("")
        if not days:
            lines.append("No activities recorded for this period.")
        else:
            for i, day in enumerate(days):
                if i > 0:
                    lines.append("")
                lines.append(f"Date: {format_display_date(day['report_date'])}")
                lines.append("Activities:")
                for idx, text in enumerate(day["activities"], start=1):
                    lines.append(f"{idx}. {text}")

    lines.append("")
    lines.append(f"Total Days: {total_days}")
    lines.append(f"Total Activities: {total_activities}")
    return "\n".join(lines)


def generate_daily_report_text(owner_id: int, date_str: str, *, settings=None, client=None) -> str:
    request = resolve_daily_request(date_str)
    record = get_report_activities(owner_id, request.start_date, settings=settings, client=client)
    records = [record] if record else []
    return format_report(request, records)


def generate_period_report_text(
    owner_id: int,
    request: ReportRequest,
    *,
    settings=None,
    client=None,
) -> str:
    records = get_report_activities_by_date_range(
        owner_id,
        request.start_date,
        request.end_date,
        settings=settings,
        client=client,
    )
    return format_report(request, records)


def generate_weekly_report_text(owner_id: int, date_str: str, *, settings=None, client=None) -> str:
    request = resolve_weekly_request(date_str)
    return generate_period_report_text(owner_id, request, settings=settings, client=client)


def generate_monthly_report_text(owner_id: int, month_str: str, *, settings=None, client=None) -> str:
    request = resolve_monthly_request(month_str)
    return generate_period_report_text(owner_id, request, settings=settings, client=client)


def generate_range_report_text(owner_id: int, start_str: str, end_str: str, *, settings=None, client=None) -> str:
    request = resolve_range_request(start_str, end_str)
    return generate_period_report_text(owner_id, request, settings=settings, client=client)


def get_report_source_days_for_request(
    owner_id: int,
    request: ReportRequest,
    *,
    settings=None,
    client=None,
) -> list[dict[str, Any]]:
    """Return normalized source day records for a report request.

    This is used by AI summarization so Gemini receives only the minimum
    necessary report data (dates + activity text) for the requested period.
    """
    if request.kind == "daily":
        record = get_report_activities(owner_id, request.start_date, settings=settings, client=client)
        records = [record] if record else []
    else:
        records = get_report_activities_by_date_range(
            owner_id,
            request.start_date,
            request.end_date,
            settings=settings,
            client=client,
        )
    return normalize_day_records(records)


def generate_ai_report_text(
    owner_id: int,
    request: ReportRequest,
    *,
    settings=None,
    client=None,
    summarizer=None,
) -> str:
    """Generate a report containing original records plus an explicit AI summary.

    The AI summary is generated only when this function is called (explicit AI
    request path). Original stored activities remain the authoritative source.
    """
    source_days = get_report_source_days_for_request(owner_id, request, settings=settings, client=client)
    original_report = format_report(request, source_days)

    # Do not send empty reports to Gemini.
    if not source_days:
        return (
            original_report
            + "\n\n"
            + "AI SUMMARY (GENERATED FROM STORED ACTIVITIES)\n"
            + "AI summary unavailable: no stored activities were found for this period.\n\n"
            + "Note: Original activities above remain the source of truth."
        )

    from gemini import summarize_report  # Local import keeps non-AI paths independent.

    summary_fn = summarizer or summarize_report
    ai_summary = summary_fn(
        report_kind=request.kind,
        period_label=request.label,
        day_records=source_days,
        settings=settings,
    )

    return (
        original_report
        + "\n\n"
        + "AI SUMMARY (GENERATED FROM STORED ACTIVITIES)\n"
        + ai_summary.strip()
        + "\n\n"
        + "Note: AI summary is generated from stored activities and may omit details. Original activities above remain the source of truth."
    )


def generate_daily_ai_report_text(owner_id: int, date_str: str, *, settings=None, client=None, summarizer=None) -> str:
    request = resolve_daily_request(date_str)
    return generate_ai_report_text(owner_id, request, settings=settings, client=client, summarizer=summarizer)


def generate_weekly_ai_report_text(owner_id: int, date_str: str, *, settings=None, client=None, summarizer=None) -> str:
    request = resolve_weekly_request(date_str)
    return generate_ai_report_text(owner_id, request, settings=settings, client=client, summarizer=summarizer)


def generate_monthly_ai_report_text(owner_id: int, month_str: str, *, settings=None, client=None, summarizer=None) -> str:
    request = resolve_monthly_request(month_str)
    return generate_ai_report_text(owner_id, request, settings=settings, client=client, summarizer=summarizer)


def generate_range_ai_report_text(owner_id: int, start_str: str, end_str: str, *, settings=None, client=None, summarizer=None) -> str:
    request = resolve_range_request(start_str, end_str)
    return generate_ai_report_text(owner_id, request, settings=settings, client=client, summarizer=summarizer)


def get_today_display_date() -> str:
    # Utility for help/examples if needed; uses Asia/Kolkata through config.
    today = datetime.now(get_app_timezone()).date()
    return today.strftime(DATE_DISPLAY_FORMAT)
