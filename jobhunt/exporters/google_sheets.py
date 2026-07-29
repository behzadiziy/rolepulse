"""Google Sheets sync — appends each day's new jobs to a tracking sheet.

Append-only by design. The sheet doubles as an application tracker: the
STATUS / Date applied / Notes columns are yours to edit by hand, and nothing
here ever overwrites an existing row.

Auth is a service account, which is what makes this work unattended at 10:00
with no browser and no token to refresh. Share the sheet with the service
account's email address (Editor) or every call returns 403.

The google-auth import is deferred so the rest of the app still runs when the
dependency or the credentials are absent.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..common.dates import now_utc
from ..domain.scoring import effective_score
from ..models import Job

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
REQUEST_TIMEOUT = 60

# Mirrors worklist.csv, plus a date stamp and a traceable fingerprint.
# The blank columns are the ones you fill in by hand.
COLUMNS = [
    "Date added", "Priority", "Track", "Rank", "Age", "Role", "Company",
    "Source", "Link", "STATUS", "Date applied", "Applied via",
    "Follow-up sent", "Notes", "Fingerprint",
]

URGENT_RANK = 85
DEFAULT_STATUS = "Not started"


@dataclass
class SheetStatus:
    """Outcome of one sync, reported to Telegram and the console."""

    enabled: bool = False
    ok: bool = False
    appended: int = 0
    spreadsheet_title: str = ""
    sheet_name: str = ""
    url: str = ""
    error: str = ""
    skipped_reason: str = ""
    created_tab: bool = False
    wrote_header: bool = False

    @property
    def updated(self) -> bool:
        return self.ok and self.appended > 0

    def describe(self) -> str:
        if not self.enabled:
            return f"not configured ({self.skipped_reason})" if self.skipped_reason else "disabled"
        if not self.ok:
            return f"FAILED — {self.error}"
        if self.appended == 0:
            return "unchanged (nothing new to add)"
        return f"updated — {self.appended} row{'s' if self.appended != 1 else ''} appended"


@dataclass
class SheetsSettings:
    credentials_file: Path | None = None
    spreadsheet_id: str = ""
    sheet_name: str = "Jobs"
    enabled: bool = field(default=False)

    @property
    def configured(self) -> bool:
        return bool(
            self.spreadsheet_id
            and self.credentials_file
            and Path(self.credentials_file).exists()
        )

    def why_not(self) -> str:
        if not self.spreadsheet_id:
            return "GOOGLE_SPREADSHEET_ID not set in .env"
        if not self.credentials_file:
            return "GOOGLE_CREDENTIALS_FILE not set in .env"
        if not Path(self.credentials_file).exists():
            return f"credentials file not found: {self.credentials_file}"
        return ""


class SheetsError(RuntimeError):
    pass


class GoogleSheetsSync:
    def __init__(self, settings: SheetsSettings):
        self.settings = settings
        self._session = None
        # The tab name as Google actually spells it. Sheets treats tab names
        # as case-insensitive for uniqueness, so a config of "Jobs" must match
        # an existing "jobs" rather than trying to create a second one.
        self._tab: str | None = None

    # ── public API ───────────────────────────────────────────────────────────

    def sync(self, jobs: list[Job]) -> SheetStatus:
        """Append `jobs` to the sheet. Safe to call with an empty list."""
        status = SheetStatus(sheet_name=self.settings.sheet_name)

        if not self.settings.configured:
            status.skipped_reason = self.settings.why_not()
            return status

        status.enabled = True
        status.url = self.spreadsheet_url()

        try:
            title, tabs = self._describe()
            status.spreadsheet_title = title

            self._tab = _match_tab(self.settings.sheet_name, tabs)
            if self._tab is None:
                self._create_tab()
                self._tab = self.settings.sheet_name
                status.created_tab = True
            status.sheet_name = self._tab

            if self._header_missing():
                self._write_header()
                status.wrote_header = True

            if jobs:
                status.appended = self._append(jobs)

            status.ok = True
        except Exception as exc:  # noqa: BLE001 - surfaced in the status report
            status.ok = False
            status.error = _describe(exc)

        return status

    def check(self) -> SheetStatus:
        """Verify access without writing any job rows."""
        return self.sync([])

    def spreadsheet_url(self) -> str:
        if not self.settings.spreadsheet_id:
            return ""
        return f"https://docs.google.com/spreadsheets/d/{self.settings.spreadsheet_id}"

    def service_account_email(self) -> str:
        """Read the client_email out of the key file, for the sharing step."""
        try:
            data = json.loads(Path(self.settings.credentials_file).read_text())
            return data.get("client_email", "")
        except Exception:  # noqa: BLE001
            return ""

    # ── internals ────────────────────────────────────────────────────────────

    @property
    def session(self):
        """Authorised HTTP session. google-auth is imported lazily so the app
        still starts when the dependency is missing."""
        if self._session is not None:
            return self._session
        try:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2 import service_account
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise SheetsError(
                "google-auth is not installed. Run: pip install -r requirements.txt"
            ) from exc

        credentials = service_account.Credentials.from_service_account_file(
            str(self.settings.credentials_file), scopes=SCOPES
        )
        self._session = AuthorizedSession(credentials)
        return self._session

    def _request(self, method: str, path: str, **kwargs):
        url = f"{SHEETS_API}/{self.settings.spreadsheet_id}{path}"
        response = self.session.request(method, url, timeout=REQUEST_TIMEOUT, **kwargs)
        if not response.ok:
            raise SheetsError(_api_error(response))
        return response.json() if response.content else {}

    def _describe(self) -> tuple[str, set[str]]:
        payload = self._request(
            "GET", "", params={"fields": "properties.title,sheets.properties.title"}
        )
        title = payload.get("properties", {}).get("title", "")
        tabs = {
            s.get("properties", {}).get("title", "")
            for s in payload.get("sheets", [])
        }
        return title, tabs

    def _create_tab(self) -> None:
        self._request(
            "POST",
            ":batchUpdate",
            json={"requests": [{"addSheet": {"properties": {
                "title": self.settings.sheet_name,
                "gridProperties": {"frozenRowCount": 1},
            }}}]},
        )

    def _header_missing(self) -> bool:
        payload = self._request("GET", f"/values/{self._range('A1:O1')}")
        return not payload.get("values")

    def _write_header(self) -> None:
        self._request(
            "PUT",
            f"/values/{self._range('A1')}",
            params={"valueInputOption": "RAW"},
            json={"values": [COLUMNS]},
        )

    def _append(self, jobs: list[Job]) -> int:
        rows = [self._row(job) for job in jobs]
        payload = self._request(
            "POST",
            f"/values/{self._range('A1')}:append",
            params={
                "valueInputOption": "USER_ENTERED",
                "insertDataOption": "INSERT_ROWS",
            },
            json={"values": rows},
        )
        return payload.get("updates", {}).get("updatedRows", len(rows))

    def _range(self, cells: str) -> str:
        from urllib.parse import quote
        tab = self._tab or self.settings.sheet_name
        # Tab names containing spaces or punctuation must be quoted in A1
        # notation, and an embedded quote is escaped by doubling it.
        if not tab.replace("_", "").isalnum():
            tab = "'" + tab.replace("'", "''") + "'"
        return quote(f"{tab}!{cells}")

    @staticmethod
    def _row(job: Job) -> list:
        rank = round(effective_score(job))
        urgent = "APPLY TODAY" if (job.track == "Magento 2" or rank >= URGENT_RANK) else ""
        return [
            now_utc().strftime("%Y-%m-%d"),
            urgent,
            job.track or "",
            rank,
            job.age_label,
            job.title,
            job.company,
            job.source,
            job.url,
            DEFAULT_STATUS,
            "", "", "", "",          # filled in by hand
            job.fingerprint,
        ]


def _match_tab(wanted: str, tabs: set[str]) -> str | None:
    """Resolve a configured tab name to how Google actually spells it.

    Exact match first, then case-insensitive — Sheets will not allow both
    "Jobs" and "jobs" to exist, so a case-only difference is the same tab.
    """
    if wanted in tabs:
        return wanted
    folded = wanted.casefold()
    return next((tab for tab in tabs if tab.casefold() == folded), None)


def _api_error(response) -> str:
    """Turn a Sheets API error body into something actionable."""
    try:
        error = response.json().get("error", {})
        message = error.get("message", "")
        status = error.get("status", "")
    except ValueError:
        message, status = response.text[:200], ""

    if response.status_code == 403:
        return (f"{message} — share the sheet with the service account email "
                f"(Editor access)")
    if response.status_code == 404:
        return f"{message} — check GOOGLE_SPREADSHEET_ID"
    return f"HTTP {response.status_code} {status}: {message}"[:300]


def _describe(exc: Exception) -> str:
    if isinstance(exc, SheetsError):
        return str(exc)
    return f"{type(exc).__name__}: {str(exc)[:160]}"
