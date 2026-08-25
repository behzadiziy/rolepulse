"""Google Sheets sync — appends each day's new jobs to per-track tabs.

Jobs are routed to one of four tabs based on their track: AI Automation,
PHP / Laravel, Magento 2, and DevOps. Each tab has its own header, schema
migration, and append logic.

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
from ..domain.tracks import TRACK_ORDER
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

# Tab names for each track. The keys are the track names from tracks.py;
# the values are used as Google Sheets tab titles.
TAB_NAMES: dict[str, str] = {
    "Magento 2": "Magento 2",
    "PHP / Laravel": "PHP / Laravel",
    "AI Automation": "AI Automation",
    "DevOps": "DevOps",
}

# Accent colors for sheet tabs in Google Sheets RGB format (0.0 to 1.0)
TAB_COLORS: dict[str, dict[str, float]] = {
    "Magento 2": {"red": 0.95, "green": 0.39, "blue": 0.13},       # Magento Orange (#F26322)
    "PHP / Laravel": {"red": 0.39, "green": 0.40, "blue": 0.95},   # Indigo (#6366F1)
    "AI Automation": {"red": 0.06, "green": 0.73, "blue": 0.51},   # Emerald Green (#10B981)
    "DevOps": {"red": 0.01, "green": 0.52, "blue": 0.78},          # Sky Blue (#0284C7)
    "Jobs (archived)": {"red": 0.58, "green": 0.64, "blue": 0.72}, # Slate Gray (#94A3B8)
    "jobs (archived)": {"red": 0.58, "green": 0.64, "blue": 0.72},
}

# Columns that look cleaner with centered alignment
CENTER_COLUMNS: set[str] = {
    "Date added", "Posted date", "Date accuracy", "Age at add", "Priority",
    "Track", "Rank", "Fit score", "STATUS", "Date applied", "Follow-up sent",
}


@dataclass
class SheetStatus:
    """Outcome of one tab sync, reported to Telegram and the console."""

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


def describe_multi(statuses: "list[SheetStatus]") -> str:
    """One-line summary of a per-track sync for the console and Telegram."""
    if not statuses:
        return "no tabs to sync"

    # If none are enabled, report why the first one was skipped.
    if not any(s.enabled for s in statuses):
        s = statuses[0]
        return f"not configured ({s.skipped_reason})" if s.skipped_reason else "disabled"

    enabled = [s for s in statuses if s.enabled]
    failed = [s for s in enabled if not s.ok]
    if failed:
        tabs = ", ".join(s.sheet_name for s in failed)
        return f"FAILED — {failed[0].error} (tabs: {tabs})"

    total = sum(s.appended for s in enabled)
    if total == 0:
        return "unchanged (nothing new to add)"

    parts = []
    for s in enabled:
        if s.appended:
            parts.append(f"{s.appended} → {s.sheet_name}")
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

    def sync(self, jobs: list[Job]) -> "list[SheetStatus]":
        """Route `jobs` to per-track tabs and append. Returns one status per tab.

        On the first run after the per-track split, existing rows in the
        legacy single tab are migrated to their correct track tabs.
        """
        if not self.settings.configured:
            reason = self.settings.why_not()
            return [SheetStatus(skipped_reason=reason)]

        try:
            title, tabs = self._describe()
        except Exception as exc:  # noqa: BLE001 - surfaced in the status report
            return [SheetStatus(enabled=True, error=_describe(exc))]

        url = self.spreadsheet_url()

        # Group new jobs by track, ignoring any without one.
        by_track: dict[str, list[Job]] = {track: [] for track in TRACK_ORDER}
        for job in jobs:
            if job.track in by_track:
                by_track[job.track].append(job)

        # Migrate existing rows from the legacy single tab, if present.
        migrated_rows = self._maybe_migrate_legacy(tabs)

        statuses: list[SheetStatus] = []
        for track in TRACK_ORDER:
            tab_name = TAB_NAMES.get(track, track)
            track_jobs = by_track.get(track, [])

            # Also include any rows that were migrated from the legacy tab.
            migrated_for_track = migrated_rows.get(track, [])

            status = self._sync_tab(
                tab_name, track_jobs, tabs, title, url,
                migrated_data=migrated_for_track,
            )
            statuses.append(status)

        return statuses

    def check(self) -> "list[SheetStatus]":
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

    # ── per-tab sync ─────────────────────────────────────────────────────────

    def _sync_tab(
        self, tab_name: str, jobs: list[Job], tabs: set[str],
        spreadsheet_title: str, url: str,
        migrated_data: "list[list[str]] | None" = None,
    ) -> SheetStatus:
        """Create/validate one tab and append jobs to it."""
        status = SheetStatus(
            sheet_name=tab_name,
            spreadsheet_title=spreadsheet_title,
            url=url,
            enabled=True,
        )

        try:
            self._tab = _match_tab(tab_name, tabs)
            if self._tab is None:
                self._create_tab(tab_name)
                self._tab = tab_name
                tabs.add(tab_name)
                status.created_tab = True
            status.sheet_name = self._tab

            self._ensure_schema(status)

            # Write migrated rows from the legacy tab first, before new jobs.
            if migrated_data:
                self._append_rows(migrated_data)
                status.migrated_rows = len(migrated_data)

            if jobs:
                status.appended = self._append(jobs)

            if status.created_tab or status.wrote_header:
                self._style_tab(self._tab)

            status.ok = True
        except Exception as exc:  # noqa: BLE001 - surfaced in the status report
            status.ok = False
            status.error = _describe(exc)

        return status

    # ── legacy tab migration ─────────────────────────────────────────────────

    def _maybe_migrate_legacy(self, tabs: set[str]) -> dict[str, list[list[str]]]:
        """If the old single "Jobs" tab exists, read its rows, group by Track
        column, and return them keyed by track name. The legacy tab is renamed
        to "Jobs (archived)" after migration.

        Returns an empty dict if there is nothing to migrate.
        """
        legacy_name = _match_tab(self.settings.sheet_name, tabs)
        if legacy_name is None:
            return {}

        # If any of the per-track tabs already exist, migration has already
        # happened (or the user set things up manually). Don't re-migrate.
        for track in TRACK_ORDER:
            tab_name = TAB_NAMES.get(track, track)
            if _match_tab(tab_name, tabs) is not None:
                return {}

        self._tab = legacy_name
        existing = self._read_all()
        if not existing or len(existing) < 2:
            # Empty or header-only — nothing to migrate.
            return {}

        header = existing[0]

        # Back up the legacy tab before doing anything destructive.
        if self.settings.backup_dir is not None:
            self._backup(existing)

        # Find the Track column index in the old header.
        canonical = [RENAMED_COLUMNS.get(name, name) for name in header]
        if "Track" not in canonical:
            # No Track column → can't classify rows.
            return {}

        # Remap rows to the current schema, then group by track.
        remapped = _remap_rows(header, existing[1:])
        by_track: dict[str, list[list[str]]] = {}
        for row in remapped:
            track_value = row[COLUMNS.index("Track")]
            if track_value in TAB_NAMES:
                by_track.setdefault(track_value, []).append(row)

        # Rename the legacy tab so it doesn't get picked up again.
        self._rename_tab(legacy_name, f"{legacy_name} (archived)")
        tabs.discard(legacy_name)
        tabs.add(f"{legacy_name} (archived)")

        return by_track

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

    def _create_tab(self, tab_name: str | None = None) -> None:
        name = tab_name or self.settings.sheet_name
        props: dict = {
            "title": name,
            "gridProperties": {"frozenRowCount": 1},
        }
        if name in TAB_COLORS:
            props["tabColorStyle"] = {"rgbColor": TAB_COLORS[name]}
        self._request(
            "POST",
            ":batchUpdate",
            json={"requests": [{"addSheet": {"properties": props}}]},
        )

    def apply_styles(self) -> dict[str, bool]:
        """Apply visual styling, tab colors, banding, and formatting across all tabs."""
        if not self.settings.configured:
            return {}

        payload = self._request(
            "GET", "", params={"fields": "sheets(properties(sheetId,title),bandedRanges,conditionalFormats)"}
        )

        all_requests: list[dict] = []
        styled_tabs: dict[str, bool] = {}

        for s in payload.get("sheets", []):
            props = s.get("properties", {})
            title = props.get("title", "")
            sheet_id = props.get("sheetId")
            if sheet_id is None:
                continue

            has_banding = bool(s.get("bandedRanges"))
            has_rules = bool(s.get("conditionalFormats"))

            reqs = build_styling_requests(
                sheet_id=sheet_id,
                tab_name=title,
                has_banding=has_banding,
                has_rules=has_rules,
            )
            all_requests.extend(reqs)
            styled_tabs[title] = True

        if all_requests:
            self._request("POST", ":batchUpdate", json={"requests": all_requests})

        return styled_tabs

    def _style_tab(self, tab_name: str) -> None:
        """Apply styling to a single tab by name."""
        try:
            payload = self._request(
                "GET", "", params={"fields": "sheets(properties(sheetId,title),bandedRanges,conditionalFormats)"}
            )
            for s in payload.get("sheets", []):
                props = s.get("properties", {})
                if props.get("title") == tab_name:
                    sheet_id = props.get("sheetId")
                    if sheet_id is not None:
                        reqs = build_styling_requests(
                            sheet_id=sheet_id,
                            tab_name=tab_name,
                            has_banding=bool(s.get("bandedRanges")),
                            has_rules=bool(s.get("conditionalFormats")),
                        )
                        if reqs:
                            self._request("POST", ":batchUpdate", json={"requests": reqs})
                    break
        except Exception:  # noqa: BLE001 - non-critical enhancement
            pass

    def _rename_tab(self, old_name: str, new_name: str) -> None:
        """Rename a tab. Used to archive the legacy single tab after migration."""
        # We need the sheet ID (not the name) for the rename request.
        payload = self._request(
            "GET", "", params={"fields": "sheets.properties"}
        )
        sheet_id = None
        for s in payload.get("sheets", []):
            props = s.get("properties", {})
            if props.get("title") == old_name:
                sheet_id = props.get("sheetId")
                break
        if sheet_id is None:
            return  # Tab not found — nothing to rename.
        self._request(
            "POST",
            ":batchUpdate",
            json={"requests": [{"updateSheetProperties": {
                "properties": {"sheetId": sheet_id, "title": new_name},
                "fields": "title",
            }}]},
        )

    def delete_tab(self, tab_name: str) -> bool:
        """Delete a tab by title."""
        payload = self._request(
            "GET", "", params={"fields": "sheets.properties"}
        )
        for s in payload.get("sheets", []):
            props = s.get("properties", {})
            if props.get("title", "").casefold() == tab_name.casefold():
                sheet_id = props.get("sheetId")
                if sheet_id is not None:
                    self._request(
                        "POST",
                        ":batchUpdate",
                        json={"requests": [{"deleteSheet": {"sheetId": sheet_id}}]},
                    )
                    return True
        return False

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
        return self._append_rows(rows)

    def _append_rows(self, rows: list[list]) -> int:
        """Append pre-built rows to the current tab."""
        payload = self._request(
            "POST",
            f"/values/{self._range('A1')}:append",
            params={
                "valueInputOption": "RAW",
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
        return quote(f"{tab}!{cells}", safe="")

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


def build_styling_requests(
    sheet_id: int,
    tab_name: str,
    has_banding: bool = False,
    has_rules: bool = False,
) -> list[dict]:
    """Generate Google Sheets batchUpdate requests for professional visual styling.

    - Tab color accent & frozen top row
    - Dark slate header with white bold text & vertical centering (11pt)
    - High-contrast dark charcoal data text (11pt), middle vertically, CLIP wrap strategy
    - Center-aligned metrics, dates, and status
    - Interactive dropdown (data validation) for STATUS column
    - Alternating row colors (zebra striping)
    - Conditional formatting (APPLY TODAY highlight, STATUS color coding)
    - Column auto-resizing
    """
    requests: list[dict] = []
    num_cols = len(COLUMNS)

    # 1. Tab Color & Frozen Header Row
    props: dict = {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}}
    fields = "gridProperties.frozenRowCount"
    if tab_name in TAB_COLORS:
        props["tabColorStyle"] = {"rgbColor": TAB_COLORS[tab_name]}
        fields += ",tabColorStyle"

    requests.append({
        "updateSheetProperties": {
            "properties": props,
            "fields": fields,
        }
    })

    # 2. Header Row Formatting (Dark Slate #1E293B, Bold White Text, 11pt, Middle Vertically)
    requests.append({
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 0,
                "endRowIndex": 1,
                "startColumnIndex": 0,
                "endColumnIndex": num_cols,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": {"red": 0.12, "green": 0.16, "blue": 0.23},
                    "textFormat": {
                        "foregroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0},
                        "fontSize": 11,
                        "bold": True,
                    },
                    "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "CLIP",
                }
            },
            "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment,wrapStrategy)",
        }
    })

    # 3. Data Rows Formatting (11pt, Dark Charcoal Text #0F172A, Middle Vertically, Wrap CLIP)
    requests.append({
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 1,
                "startColumnIndex": 0,
                "endColumnIndex": num_cols,
            },
            "cell": {
                "userEnteredFormat": {
                    "textFormat": {
                        "foregroundColor": {"red": 0.06, "green": 0.09, "blue": 0.16},
                        "fontSize": 11,
                        "bold": False,
                    },
                    "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "CLIP",
                }
            },
            "fields": "userEnteredFormat(textFormat(foregroundColor,fontSize,bold),verticalAlignment,wrapStrategy)",
        }
    })

    # 4. Center-align specific columns across all data rows and headers
    for idx, col in enumerate(COLUMNS):
        if col in CENTER_COLUMNS:
            requests.append({
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 0,
                        "startColumnIndex": idx,
                        "endColumnIndex": idx + 1,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "CENTER",
                        }
                    },
                    "fields": "userEnteredFormat.horizontalAlignment",
                }
            })

    # 5. Interactive Dropdown Data Validation for STATUS column
    if "STATUS" in COLUMNS:
        s_idx = COLUMNS.index("STATUS")
        requests.append({
            "setDataValidation": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 1,
                    "startColumnIndex": s_idx,
                    "endColumnIndex": s_idx + 1,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [
                            {"userEnteredValue": "Not started"},
                            {"userEnteredValue": "Applied"},
                            {"userEnteredValue": "Interview"},
                            {"userEnteredValue": "Offer"},
                            {"userEnteredValue": "Rejected"},
                        ],
                    },
                    "inputMessage": "Select application status",
                    "strict": False,
                    "showCustomUi": True,
                },
            }
        })

    # 6. Alternating Row Colors (Zebra Striping)
    if not has_banding:
        requests.append({
            "addBanding": {
                "bandedRange": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 0,
                        "startColumnIndex": 0,
                        "endColumnIndex": num_cols,
                    },
                    "rowProperties": {
                        "headerColor": {"red": 0.12, "green": 0.16, "blue": 0.23},
                        "firstBandColor": {"red": 1.0, "green": 1.0, "blue": 1.0},
                        "secondBandColor": {"red": 0.96, "green": 0.97, "blue": 0.99},
                    },
                }
            }
        })

    # 7. Conditional Formatting (Priority & STATUS columns)
    if not has_rules:
        # Priority = "APPLY TODAY"
        if "Priority" in COLUMNS:
            p_idx = COLUMNS.index("Priority")
            requests.append({
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [{
                            "sheetId": sheet_id,
                            "startRowIndex": 1,
                            "startColumnIndex": p_idx,
                            "endColumnIndex": p_idx + 1,
                        }],
                        "booleanRule": {
                            "condition": {
                                "type": "TEXT_EQ",
                                "values": [{"userEnteredValue": "APPLY TODAY"}],
                            },
                            "format": {
                                "backgroundColor": {"red": 0.99, "green": 0.89, "blue": 0.89},
                                "textFormat": {
                                    "foregroundColor": {"red": 0.60, "green": 0.11, "blue": 0.11},
                                    "bold": True,
                                },
                            },
                        },
                    },
                    "index": 0,
                }
            })

        # STATUS column rules
        if "STATUS" in COLUMNS:
            s_idx = COLUMNS.index("STATUS")
            status_styles = [
                ("Applied", {"red": 0.86, "green": 0.92, "blue": 0.99}, {"red": 0.12, "green": 0.25, "blue": 0.69}, True),
                ("Interview", {"red": 0.99, "green": 0.95, "blue": 0.78}, {"red": 0.57, "green": 0.25, "blue": 0.05}, True),
                ("Offer", {"red": 0.82, "green": 0.98, "blue": 0.90}, {"red": 0.02, "green": 0.37, "blue": 0.27}, True),
                ("Rejected", {"red": 0.95, "green": 0.96, "blue": 0.96}, {"red": 0.42, "green": 0.45, "blue": 0.50}, False),
            ]
            for val, bg, fg, bold in status_styles:
                requests.append({
                    "addConditionalFormatRule": {
                        "rule": {
                            "ranges": [{
                                "sheetId": sheet_id,
                                "startRowIndex": 1,
                                "startColumnIndex": s_idx,
                                "endColumnIndex": s_idx + 1,
                            }],
                            "booleanRule": {
                                "condition": {
                                    "type": "TEXT_EQ",
                                    "values": [{"userEnteredValue": val}],
                                },
                                "format": {
                                    "backgroundColor": bg,
                                    "textFormat": {"foregroundColor": fg, "bold": bold},
                                },
                            },
                        },
                    }
                })

    # 8. Auto-resize column widths
    requests.append({
        "autoResizeDimensions": {
            "dimensions": {
                "sheetId": sheet_id,
                "dimension": "COLUMNS",
                "startIndex": 0,
                "endIndex": num_cols,
            }
        }
    })

    return requests

