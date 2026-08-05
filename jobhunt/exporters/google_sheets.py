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

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..common.dates import now_utc
from ..domain.quality import date_accuracy, posted_date
from ..domain.scoring import effective_score
from ..models import Job

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
REQUEST_TIMEOUT = 60

# The order is the reading order: when a row was seen and how much to trust
# that, then how much it is worth, then what the job actually is, then where
# it came from, then your own tracking of it.
#
# "Age at add" is deliberately named for when it was measured — it is a
# snapshot, not a live value, and a row saved last week still says what it
# said then. "Posted date" is the absolute date that does not rot.
COLUMNS = [
    "Date added", "Posted date", "Date accuracy", "Age at add", "Priority",
    "Track", "Rank", "Fit score", "Fit verdict", "CV gaps", "Role", "Company",
    "Real location", "Remote policy", "Salary", "Seniority",
    "Visa / sponsorship", "Source", "Provider", "Link", "STATUS",
    "Date applied", "Applied via", "Follow-up sent", "Notes", "Fingerprint",
]

# Written by the optional LLM layer's CV-fit task, and blank without a CV.
# Named here rather than inferred so a column that comes out empty is a
# decision, not a mapping someone forgot.
FIT_COLUMNS = ["Fit score", "Fit verdict", "CV gaps"]

# Nothing is reserved for a future stage any more; every column has an owner.
PENDING_COLUMNS: list = []

# Written by the optional LLM stage, and blank without it.
EXTRACTED_COLUMNS = [
    "Real location", "Remote policy", "Salary", "Seniority", "Visa / sponsorship",
]

# Yours. Written empty on a new row and never touched again.
MANUAL_COLUMNS = ["Date applied", "Applied via", "Follow-up sent", "Notes"]

# Columns whose name changed. Used when migrating a sheet written by an
# older version so existing values land in the right place.
RENAMED_COLUMNS = {"Age": "Age at add"}

BACKUP_PREFIX = "sheet_backup_premigration"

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
    migrated_rows: int = 0
    backup_path: Path | None = None

    @property
    def updated(self) -> bool:
        return self.ok and self.appended > 0

    def describe(self) -> str:
        if not self.enabled:
            return f"not configured ({self.skipped_reason})" if self.skipped_reason else "disabled"
        if not self.ok:
            return f"FAILED — {self.error}"
        parts = []
        if self.backup_path:
            parts.append(f"backed up to {self.backup_path.name}")
        if self.migrated_rows:
            parts.append(f"migrated {self.migrated_rows} rows to the new columns")
        if self.appended:
            parts.append(f"{self.appended} row{'s' if self.appended != 1 else ''} appended")
        if not parts:
            return "unchanged (nothing new to add)"
        return "updated — " + ", ".join(parts)


@dataclass
class SheetsSettings:
    credentials_file: Path | None = None
    spreadsheet_id: str = ""
    sheet_name: str = "Jobs"
    enabled: bool = field(default=False)
    # Where the pre-migration snapshot goes. Set from Settings.output_dir;
    # a migration will not run without it.
    backup_dir: Path | None = None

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

            self._ensure_schema(status)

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

    def _ensure_schema(self, status: SheetStatus) -> None:
        """Make the tab's header match COLUMNS, migrating existing rows.

        Appending assumes the header it was written for. A sheet created by an
        older version has a different, narrower header, so appending straight
        onto it would silently shift every value into the wrong column. Rows
        are therefore remapped by column NAME, which preserves hand-edited
        STATUS/Notes values and tolerates both added and renamed columns.
        """
        existing = self._read_all()

        if not existing:
            self._write_values([COLUMNS])
            status.wrote_header = True
            return

        header = existing[0]
        if header == COLUMNS:
            return

        # Every row in the tab is about to be rewritten, and the hand-typed
        # columns exist nowhere else — not in the database, not in the CSVs.
        # So the sheet is copied to disk first, and if that copy cannot be
        # made, nothing is rewritten.
        status.backup_path = self._backup(existing)

        remapped = _remap_rows(header, existing[1:])
        # Written in one update rather than clear-then-write: a failure
        # mid-way would otherwise leave the sheet empty.
        self._write_values([COLUMNS] + remapped)
        status.wrote_header = True
        status.migrated_rows = len(remapped)

    def _backup(self, rows: list[list[str]]) -> Path:
        """Snapshot the tab verbatim to a timestamped CSV, unmigrated."""
        if self.settings.backup_dir is None:
            raise SheetsError(
                "no backup directory configured — refusing to migrate the sheet"
            )
        directory = Path(self.settings.backup_dir)
        directory.mkdir(parents=True, exist_ok=True)
        # Timestamped rather than overwritten: a second migration must not
        # destroy the record of the first.
        path = directory / f"{BACKUP_PREFIX}_{now_utc().strftime('%Y%m%d_%H%M%S')}.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows(rows)
        return path

    def _read_all(self) -> list[list[str]]:
        payload = self._request("GET", f"/values/{self._range('A1:ZZ')}")
        return payload.get("values", [])

    def _write_values(self, values: list[list]) -> None:
        self._request(
            "PUT",
            f"/values/{self._range('A1')}",
            params={"valueInputOption": "USER_ENTERED"},
            json={"values": values},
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
        # Keyed by name and projected through COLUMNS rather than written out
        # positionally. Half the row is now placeholders, and a positional
        # list is one miscounted "" away from putting every value that
        # follows it in the wrong column.
        values = {
            "Date added": now_utc().strftime("%Y-%m-%d"),
            "Posted date": posted_date(job),
            "Date accuracy": date_accuracy(job),
            "Age at add": job.age_label,
            "Priority": urgent,
            "Track": job.track or "",
            "Rank": rank,
            "Role": job.title,
            "Company": job.company,
            "Fit score": "" if job.fit_score is None else job.fit_score,
            "Fit verdict": job.fit_verdict,
            "CV gaps": "; ".join(job.cv_gaps),
            # Blank without the LLM stage, which is the honest answer: these
            # are things the boards do not tell us in a structured field.
            "Real location": job.real_location,
            "Remote policy": job.remote_policy,
            "Salary": job.salary,
            "Seniority": job.seniority,
            "Visa / sponsorship": job.visa,
            "Source": job.source,
            "Provider": job.provider,
            "Link": job.url,
            "STATUS": DEFAULT_STATUS,
            "Fingerprint": job.fingerprint,
        }
        # Anything not named above — the pending columns and the manual ones.
        return [values.get(column, "") for column in COLUMNS]


def _remap_rows(old_header: list[str], rows: list[list[str]]) -> list[list[str]]:
    """Re-lay existing rows under the current COLUMNS, matching by name.

    Columns absent from the old sheet come through empty; columns dropped from
    COLUMNS are discarded. Renames are resolved via RENAMED_COLUMNS so a value
    written under the old name lands under the new one.
    """
    canonical = [RENAMED_COLUMNS.get(name, name) for name in old_header]
    position = {name: index for index, name in enumerate(canonical)}

    remapped = []
    for row in rows:
        padded = list(row) + [""] * (len(old_header) - len(row))
        remapped.append([
            padded[position[column]] if column in position else ""
            for column in COLUMNS
        ])
    return remapped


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
