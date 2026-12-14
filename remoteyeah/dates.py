"""Date helpers: exact JSON-LD timestamps, relative "Posted 3 weeks ago" text, and sheet cells."""
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Tuple

# A month/year in "N months ago" is approximate on RemoteYeah; 30/365 days keeps the math predictable.
_UNIT_SECONDS = {
    "second": 1,
    "sec": 1,
    "minute": 60,
    "min": 60,
    "hour": 3600,
    "hr": 3600,
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "year": 365 * 86400,
}
_RELATIVE_RE = re.compile(
    r"\b(\d+|an?|one)\s*(second|sec|minute|min|hour|hr|day|week|month|year)s?\s+ago\b",
    re.IGNORECASE,
)
# Google Sheets serial dates count days from 1899-12-30.
_SHEETS_EPOCH = date(1899, 12, 30)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_relative(text: Optional[str], now: Optional[datetime] = None) -> Optional[date]:
    """Convert "Posted 1 month ago" / "3 weeks ago" / "yesterday" into a date. None if unrecognised."""
    if not text:
        return None
    now = now or utc_now()
    lowered = " ".join(str(text).lower().split())
    if re.search(r"\b(just now|today|moments? ago)\b", lowered):
        return now.date()
    if re.search(r"\byesterday\b", lowered):
        return (now - timedelta(days=1)).date()
    match = _RELATIVE_RE.search(lowered)
    if not match:
        return None
    amount_text, unit = match.group(1), match.group(2)
    amount = int(amount_text) if amount_text.isdigit() else 1
    return (now - timedelta(seconds=amount * _UNIT_SECONDS[unit])).date()


def parse_iso_date(value: Optional[str]) -> Optional[date]:
    """Parse an ISO-8601 timestamp such as 2026-08-15T00:36:41+00:00 into a UTC date."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.date()


def resolve_posted_date(
    iso_value: Optional[str], relative_text: Optional[str], now: Optional[datetime] = None
) -> Tuple[Optional[date], str]:
    """Prefer the exact JSON-LD datePosted; fall back to the relative "Posted X ago" text."""
    exact = parse_iso_date(iso_value)
    if exact:
        return exact, "datePosted"
    relative = parse_relative(relative_text, now)
    if relative:
        return relative, "relative"
    return None, "unknown"


def parse_sheet_date(value: Any) -> Optional[date]:
    """Parse a posted_date cell read back from Google Sheets (string or serial number)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _SHEETS_EPOCH + timedelta(days=int(value))
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return _SHEETS_EPOCH + timedelta(days=int(float(text)))
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y", "%b %d, %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return parse_iso_date(text)
