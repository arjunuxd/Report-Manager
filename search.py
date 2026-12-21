"""Owner-scoped search over decrypted stored activities (Phase 7).

Search logic is kept separate from Telegram handlers and Firestore access.
It reads only through the existing secure database layer and never exposes
encryption fields or internal document metadata.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from database import get_all_report_activities
from reports import format_display_date

MIN_SEARCH_QUERY_CHARS = 1
MAX_SEARCH_QUERY_CHARS = 100
MAX_SEARCH_RESULTS = 200


class SearchRequestError(ValueError):
    """Raised when a search request is invalid."""


def validate_query(query: str) -> str:
    """Validate and normalize a search keyword without revealing internals."""
    if not isinstance(query, str):
        raise SearchRequestError("Search keyword must be text.")
    cleaned = query.strip()
    if len(cleaned) < MIN_SEARCH_QUERY_CHARS:
        raise SearchRequestError("Search keyword must not be empty.")
    if len(cleaned) > MAX_SEARCH_QUERY_CHARS:
        raise SearchRequestError(
            f"Search keyword is too long. Maximum is {MAX_SEARCH_QUERY_CHARS} characters."
        )
    return cleaned


def search_activities(
    owner_id: int,
    query: str,
    *,
    settings=None,
    client=None,
    records: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return decrypted activities whose text contains the keyword (case-insensitive).

    Results are ordered chronologically by date, then by stored activity order.
    When ``records`` is supplied it is used directly (useful for isolated tests);
    otherwise records come from the owner-validated database helper.
    """
    keyword = validate_query(query)
    needle = keyword.casefold()

    source = records
    if source is None:
        source = get_all_report_activities(owner_id, settings=settings, client=client)

    matches: list[dict[str, Any]] = []
    for record in source:
        report_date = str(record.get("report_date") or "")
        activities = record.get("activities") or []
        if not isinstance(activities, list):
            continue
        for index, item in enumerate(activities, start=1):
            if isinstance(item, Mapping):
                text = str(item.get("text") or "")
            else:
                text = str(item)
            if needle not in text.casefold():
                continue
            # Show only safe report fields; never include encryption internals.
            match: dict[str, Any] = {
                "report_date": report_date,
                "activity_index": index,
                "text": text.strip(),
            }
            if isinstance(item, Mapping):
                activity_id = item.get("id")
                if isinstance(activity_id, str) and activity_id:
                    match["id"] = activity_id
            matches.append(match)

    matches.sort(key=lambda item: (item["report_date"], item["activity_index"]))
    return matches[:MAX_SEARCH_RESULTS]


def format_search_results(keyword: str, matches: list[dict[str, Any]], *, truncated: bool = False) -> str:
    """Format search matches as a plain-text Telegram message."""
    count = len(matches)
    if count == 0:
        return f'No activities found matching "{keyword}".'

    noun = "activity" if count == 1 else "activities"
    lines = [f'Search results for "{keyword}"', f"Found {count} matching {noun}:"]

    by_date: dict[str, list[dict[str, Any]]] = {}
    for match in matches:
        by_date.setdefault(match["report_date"], []).append(match)

    for report_date in sorted(by_date):
        try:
            display_date = format_display_date(report_date)
        except Exception:
            display_date = report_date or "Unknown date"
        lines.append("")
        lines.append(f"Date: {display_date}")
        for item in sorted(by_date[report_date], key=lambda m: m["activity_index"]):
            lines.append(f"{item['activity_index']}. {item['text']}")

    if truncated:
        lines.append("")
        lines.append(f"Showing the first {MAX_SEARCH_RESULTS} matches. Narrow your keyword to see more.")

    return "\n".join(lines)
