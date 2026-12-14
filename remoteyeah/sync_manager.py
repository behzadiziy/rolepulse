"""Google Sheets sync: filter staged jobs, archive stale rows, record exclusions.

The sync is split into two steps:
  1. plan_sync()  - pure: decides what to archive / update / append / exclude. Unit tested.
  2. apply_plan() - writes to Google Sheets, re-checking every row right before it is touched.

Safety rules (enforced in both steps):
  * Rows are never deleted outright: they are copied to "Archive" first, then removed from their tab.
  * Rows whose status is "Applied" are never moved or changed.
"""
import argparse
import csv
import json
import os
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import gspread
import requests

from remoteyeah.dates import parse_sheet_date, utc_now
from remoteyeah.filters import (
    CATEGORY_KEYWORDS,
    MAX_AGE_DAYS,
    Job,
    dedup_key,
    evaluate,
    pick_newest,
    route_categories,
)

CATEGORY_TABS = list(CATEGORY_KEYWORDS.keys())
ARCHIVE_TAB = "Archive"
EXCLUDED_TAB = "Excluded"

CATEGORY_HEADERS = ["job_id", "title", "company", "posted_date", "job_age", "job_url", "tags", "scraped_date", "status", "note"]
ARCHIVE_HEADERS = CATEGORY_HEADERS + ["source_tab", "archived_date", "archive_reason"]
EXCLUDED_HEADERS = ["job_id", "title", "company", "posted_date", "job_url", "location", "employment_type", "excluded_reason", "scraped_date"]
STATUS_OPTIONS = ["Not Applied", "Applied", "Interviewing", "Offer", "Rejected", "Saved"]
COL = {name: i for i, name in enumerate(CATEGORY_HEADERS)}

PROTECTED_STATUSES = {"applied"}
DEFAULT_STATUS = "Not Applied"

# What to do with jobs older than MAX_AGE_DAYS:
#   OLD_JOBS_ACTION=archive (default) - move them to the Archive tab (Applied rows stay put)
#   OLD_JOBS_ACTION=delete            - delete them from every tab; each deleted row is first
#                                       appended to DELETED_JOBS_LOG (CSV) as a backup.
#   DELETE_APPLIED=1                  - in delete mode, also delete old rows marked "Applied".
DELETED_JOBS_LOG_DEFAULT = "deleted_jobs.csv"

# Per tab: (posted_date column, fallback date column, status column or None), 0-based.
CLEANUP_COLUMNS = {
    **{tab: (3, 7, 8) for tab in CATEGORY_TABS},
    ARCHIVE_TAB: (3, 7, 8),
    EXCLUDED_TAB: (3, 8, None),
}


def env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.split("#")[0].strip().lower() in ("1", "true", "yes", "on")


def select_old_rows(
    values: List[List[Any]],
    columns: Tuple[int, int, Optional[int]],
    today: date,
    max_age_days: int = MAX_AGE_DAYS,
    delete_applied: bool = False,
) -> List[Tuple[int, List[Any]]]:
    """Rows (1-based row number, values) whose posted date (or fallback date) is too old.

    Rows with no readable date are kept. "Applied" rows are kept unless delete_applied is set.
    """
    posted_col, fallback_col, status_col = columns
    selected = []
    for row_number, row in enumerate(values[1:], start=2):
        if not row or not str(row[0]).strip():
            continue
        cell = lambda i: row[i] if i is not None and i < len(row) else ""  # noqa: E731
        when = parse_sheet_date(cell(posted_col)) or parse_sheet_date(cell(fallback_col))
        if when is None or (today - when).days <= max_age_days:
            continue
        if status_col is not None and is_protected(cell(status_col)) and not delete_applied:
            continue
        selected.append((row_number, list(row)))
    return selected

# Reads posted_date from its own row, so it stays correct when rows are moved, sorted or archived.
AGE_FORMULA = (
    '=IF(INDEX($D:$D,ROW())="","",'
    'IF(TODAY()-INDEX($D:$D,ROW())=0,"Today (<24h)",'
    'IF(TODAY()-INDEX($D:$D,ROW())=1,"1 day ago",'
    '(TODAY()-INDEX($D:$D,ROW()))&" days ago")))'
)


def is_protected(status: Any) -> bool:
    return str(status or "").strip().lower() in PROTECTED_STATUSES


def safe_text(value: Any) -> str:
    """Stop scraped text that starts with = + - @ from being run as a formula (USER_ENTERED writes)."""
    text = str(value if value is not None else "")
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


# --------------------------------------------------------------------------------------------
# Plan data structures
# --------------------------------------------------------------------------------------------


@dataclass
class SheetRow:
    tab: str
    row_number: int  # 1-based row in the sheet (row 1 is the header)
    values: List[Any]

    def cell(self, name: str) -> Any:
        index = COL[name]
        return self.values[index] if index < len(self.values) else ""

    @property
    def job_id(self) -> str:
        return str(self.cell("job_id")).strip()

    @property
    def status(self) -> str:
        return str(self.cell("status")).strip()

    @property
    def protected(self) -> bool:
        return is_protected(self.status)

    @property
    def posted(self) -> Optional[date]:
        return parse_sheet_date(self.cell("posted_date"))

    @property
    def key(self) -> str:
        return dedup_key(str(self.cell("company")), str(self.cell("title")))


@dataclass
class SheetState:
    tabs: Dict[str, List[SheetRow]]
    archive_ids: set = field(default_factory=set)
    excluded_ids: set = field(default_factory=set)


@dataclass
class ArchiveMove:
    row: SheetRow
    reason: str


@dataclass
class RowUpdate:
    row: SheetRow  # the older copy already in the sheet
    job: Job       # the newer copy that replaces its job data (status and note are kept)


@dataclass
class NewRow:
    tab: str
    job: Job


@dataclass
class Exclusion:
    job: Job
    reasons: List[str]


@dataclass
class SyncPlan:
    archive: List[ArchiveMove] = field(default_factory=list)
    updates: List[RowUpdate] = field(default_factory=list)
    appends: List[NewRow] = field(default_factory=list)
    excluded: List[Exclusion] = field(default_factory=list)
    skipped_existing: int = 0

    def summary(self) -> Dict[str, Any]:
        return {
            "archive": dict(Counter(m.row.tab for m in self.archive)),
            "archive_reasons": dict(Counter(m.reason.split(" (")[0].split(" of ")[0] for m in self.archive)),
            "updates": dict(Counter(u.row.tab for u in self.updates)),
            "appends": dict(Counter(a.tab for a in self.appends)),
            "excluded": len(self.excluded),
            "excluded_reasons": dict(Counter(_reason_kind(r) for e in self.excluded for r in e.reasons)),
            "skipped_existing": self.skipped_existing,
        }


def _reason_kind(reason: str) -> str:
    return reason.split(":")[0].split(" (")[0].split(" \"")[0]


# --------------------------------------------------------------------------------------------
# Planning (pure)
# --------------------------------------------------------------------------------------------


def plan_sync(
    state: SheetState,
    staged_jobs: Sequence[Job],
    today: date,
    max_age_days: int = MAX_AGE_DAYS,
    archive_old: bool = True,
) -> SyncPlan:
    plan = SyncPlan()

    # ---- A. Existing rows: archive stale rows and older duplicates (never "Applied") ----------
    remaining: Dict[str, List[SheetRow]] = {}
    for tab, rows in state.tabs.items():
        reasons: Dict[int, List[str]] = defaultdict(list)

        for row in rows:
            posted = row.posted
            if archive_old and not row.protected and posted and (today - posted).days > max_age_days:
                reasons[row.row_number].append(f"Older than {max_age_days} days (posted {posted.isoformat()})")

        groups: Dict[str, List[SheetRow]] = defaultdict(list)
        for row in rows:
            groups[row.key].append(row)
        for group in groups.values():
            if len(group) < 2:
                continue
            applied = [r for r in group if r.protected]
            if applied:
                for row in group:
                    if not row.protected:
                        reasons[row.row_number].append(f"Duplicate of applied job {applied[0].job_id}")
            else:
                newest = max(group, key=lambda r: (r.posted or date.min, r.row_number))
                for row in group:
                    if row is not newest:
                        reasons[row.row_number].append(f"Duplicate of newer {newest.job_id}")

        for row in rows:
            if row.row_number in reasons:
                assert not row.protected
                plan.archive.append(ArchiveMove(row, "; ".join(reasons[row.row_number])))
        remaining[tab] = [r for r in rows if r.row_number not in reasons]

    # ---- B. Newly scraped jobs ----------------------------------------------------------------
    known_ids = {r.job_id for rows in state.tabs.values() for r in rows} | state.archive_ids | state.excluded_ids
    candidates = [j for j in staged_jobs if j.job_id not in known_ids]
    plan.skipped_existing = len(staged_jobs) - len(candidates)

    applied_by_key: Dict[str, SheetRow] = {}
    for rows in state.tabs.values():
        for row in rows:
            if row.protected:
                applied_by_key.setdefault(row.key, row)

    by_key: Dict[str, List[Job]] = defaultdict(list)
    for job in candidates:
        by_key[dedup_key(job.company, job.title)].append(job)

    for key, copies in by_key.items():
        newest, older = pick_newest(copies)
        for job in older:
            plan.excluded.append(Exclusion(job, [f"Duplicate of newer copy {newest.job_id}"]))

        reasons = evaluate(newest, today)
        tabs = route_categories(newest.title, newest.skills)
        if not tabs:
            reasons.append("No matching category (title/skills)")
        if reasons:
            plan.excluded.append(Exclusion(newest, reasons))
            continue

        if key in applied_by_key:
            row = applied_by_key[key]
            plan.excluded.append(Exclusion(newest, [f"Already applied: {row.job_id} in {row.tab}"]))
            continue

        acted = False
        duplicate_notes = []
        for tab in tabs:
            if tab not in remaining:
                duplicate_notes.append(f"Tab '{tab}' missing")
                continue
            existing = next((r for r in remaining[tab] if r.key == key and not r.protected), None)
            if existing is None:
                plan.appends.append(NewRow(tab, newest))
                acted = True
            elif newest.posted_date and (existing.posted is None or newest.posted_date > existing.posted):
                plan.updates.append(RowUpdate(existing, newest))
                acted = True
            else:
                duplicate_notes.append(f"Duplicate of {existing.job_id} already in {tab}")
        if not acted:
            plan.excluded.append(Exclusion(newest, duplicate_notes or ["Duplicate"]))

    return plan


# --------------------------------------------------------------------------------------------
# Row builders
# --------------------------------------------------------------------------------------------


def category_row(job: Job) -> List[Any]:
    return [
        safe_text(job.job_id),
        safe_text(job.title),
        safe_text(job.company),
        job.posted_date.isoformat() if job.posted_date else "",
        AGE_FORMULA,
        safe_text(job.job_url),
        safe_text(", ".join(job.tags)),
        job.scraped_date,
        DEFAULT_STATUS,
        "",
    ]


def archive_row(move: ArchiveMove, archived_on: date) -> List[Any]:
    values = list(move.row.values) + [""] * (len(CATEGORY_HEADERS) - len(move.row.values))
    base, extra = values[: len(CATEGORY_HEADERS)], values[len(CATEGORY_HEADERS):]
    base[COL["job_age"]] = AGE_FORMULA
    # Any extra columns the user added to the right of "note" are kept after the archive columns.
    while extra and extra[-1] in ("", None):
        extra.pop()
    return base + [move.row.tab, archived_on.isoformat(), move.reason] + extra


def excluded_row(exclusion: Exclusion) -> List[Any]:
    job = exclusion.job
    return [
        safe_text(job.job_id),
        safe_text(job.title),
        safe_text(job.company),
        job.posted_date.isoformat() if job.posted_date else "",
        safe_text(job.job_url),
        safe_text(", ".join(job.locations) or (f"({job.location_type})" if job.location_type else "")),
        safe_text(", ".join(job.employment_types)),
        safe_text("; ".join(exclusion.reasons)),
        job.scraped_date,
    ]


# --------------------------------------------------------------------------------------------
# Staging DB
# --------------------------------------------------------------------------------------------


def load_staged_jobs(db_path: str) -> List[Job]:
    if not os.path.exists(db_path):
        return []
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM scraped_jobs").fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()

    def get(row: sqlite3.Row, key: str, default: Any = "") -> Any:
        return row[key] if key in row.keys() and row[key] is not None else default

    def as_list(raw: Any) -> List[str]:
        try:
            value = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            return [str(raw)]
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]

    jobs = []
    for row in rows:
        jobs.append(
            Job(
                job_id=get(row, "job_id"),
                title=get(row, "title"),
                company=get(row, "company"),
                job_url=get(row, "job_url"),
                posted_date=parse_sheet_date(get(row, "posted_date")),
                date_source=get(row, "date_source", "unknown"),
                locations=as_list(get(row, "locations")),
                location_type=get(row, "location_type"),
                employment_types=as_list(get(row, "employment_types")),
                description=get(row, "description"),
                skills=as_list(get(row, "skills")),
                tags=as_list(get(row, "tags")),
                scraped_date=get(row, "scraped_date"),
            )
        )
    return jobs


# --------------------------------------------------------------------------------------------
# Google Sheets I/O
# --------------------------------------------------------------------------------------------


def _column(values: List[List[Any]], row_number: int) -> str:
    index = row_number - 1
    return str(values[index][0]).strip() if index < len(values) and values[index] else ""


class SyncManager:
    def __init__(self, db_path: Optional[str] = None) -> None:
        from remoteyeah.pipelines import STAGING_DB_PATH

        self.db_path = db_path or STAGING_DB_PATH
        self.credentials_file = os.getenv("GSPREAD_CREDENTIALS_FILE", "credentials.json")
        self.sheet_name = os.getenv("GSPREAD_SHEET_NAME", "RemoteYeahJobs")
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        raw_chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
        self.chat_ids = [cid.strip() for cid in raw_chat_id.replace(";", ",").split(",") if cid.strip()]

    # ---- connection & reading -----------------------------------------------------------------

    def _open(self) -> gspread.Spreadsheet:
        gc = gspread.service_account(filename=self.credentials_file)
        return gc.open(self.sheet_name)

    def get_existing_job_ids(self) -> set:
        """Job IDs in every tab (category tabs, Archive, Excluded) - used to stop pagination early."""
        existing_ids: set = set()
        if not os.path.exists(self.credentials_file):
            print(f"WARNING: Credentials file '{self.credentials_file}' not found.")
            return existing_ids
        try:
            for worksheet in self._open().worksheets():
                for val in worksheet.col_values(1):
                    val_str = str(val).strip()
                    if val_str and val_str.lower() != "job_id":
                        existing_ids.add(val_str)
        except Exception as e:
            print(f"WARNING: Could not fetch existing Job IDs from Google Sheets: {e}")
        return existing_ids

    @staticmethod
    def ensure_tab(spreadsheet: Any, title: str, headers: List[str], create: bool) -> Optional[Any]:
        try:
            return spreadsheet.worksheet(title)
        except gspread.exceptions.WorksheetNotFound:
            if not create:
                return None
            print(f"+ Creating tab '{title}'...")
            ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=max(len(headers), 12))
            ws.update(values=[headers], range_name="A1")
            ws.freeze(rows=1)
            return ws

    def read_state(self, spreadsheet: Any, create_missing: bool) -> Tuple[SheetState, Dict[str, Any]]:
        worksheets: Dict[str, Any] = {}
        tabs: Dict[str, List[SheetRow]] = {}
        for tab in CATEGORY_TABS:
            try:
                ws = spreadsheet.worksheet(tab)
            except gspread.exceptions.WorksheetNotFound:
                print(f"WARNING: Tab '{tab}' not found in Google Sheets (run setup_sheets.py). Skipping it.")
                continue
            worksheets[tab] = ws
            values = ws.get_all_values(value_render_option="FORMULA", date_time_render_option="FORMATTED_STRING")
            tabs[tab] = [
                SheetRow(tab, index + 1, list(row))
                for index, row in enumerate(values)
                if index > 0 and str(row[0] if row else "").strip()
            ]

        state = SheetState(tabs=tabs)
        for title, headers, attr in ((ARCHIVE_TAB, ARCHIVE_HEADERS, "archive_ids"), (EXCLUDED_TAB, EXCLUDED_HEADERS, "excluded_ids")):
            ws = self.ensure_tab(spreadsheet, title, headers, create_missing)
            if ws is not None:
                worksheets[title] = ws
                setattr(state, attr, {str(v).strip() for v in ws.col_values(1)[1:] if str(v).strip()})
        return state, worksheets

    # ---- applying -----------------------------------------------------------------------------

    @staticmethod
    def _locate(ws: Any, job_id: str, expected_row: int) -> Optional[int]:
        """Find the current row of job_id (rows may have shifted) and refuse "Applied" rows."""
        col_a, col_status = ws.batch_get(["A:A", "I:I"])
        if _column(col_a, expected_row) == job_id:
            row = expected_row
        else:
            matches = [i + 1 for i, v in enumerate(col_a) if v and str(v[0]).strip() == job_id]
            if len(matches) != 1:
                return None
            row = matches[0]
        if is_protected(_column(col_status, row)):
            return None
        return row

    @staticmethod
    def _verified_rows(ws: Any, moves: Iterable[ArchiveMove]) -> Dict[int, ArchiveMove]:
        """Re-read the tab and return {current_row: move} for rows that still match and are not Applied."""
        col_a, col_status = ws.batch_get(["A:A", "I:I"])
        positions: Dict[str, List[int]] = defaultdict(list)
        for i, v in enumerate(col_a):
            if v and str(v[0]).strip():
                positions[str(v[0]).strip()].append(i + 1)
        verified: Dict[int, ArchiveMove] = {}
        for move in moves:
            job_id = move.row.job_id
            if _column(col_a, move.row.row_number) == job_id:
                candidates = [move.row.row_number]
            else:
                candidates = [p for p in positions.get(job_id, []) if p not in verified]
            row = next((p for p in candidates if p not in verified), None)
            if row is None:
                print(f"WARNING: '{job_id}' moved or vanished in '{move.row.tab}', not archiving it.")
                continue
            if is_protected(_column(col_status, row)):
                print(f"Skipping '{job_id}' in '{move.row.tab}': its status is now Applied.")
                continue
            verified[row] = move
        return verified

    @staticmethod
    def _delete_rows(ws: Any, rows: Sequence[int]) -> None:
        if not rows:
            return
        # Sheets refuses to delete every non-frozen row; keep a spare empty row if needed.
        if ws.row_count - len(rows) < 2:
            ws.add_rows(1)
        ranges: List[Tuple[int, int]] = []
        for row in sorted(set(rows), reverse=True):
            if ranges and ranges[-1][0] == row + 1:
                ranges[-1] = (row, ranges[-1][1])
            else:
                ranges.append((row, row))
        requests_body = [
            {"deleteDimension": {"range": {"sheetId": ws.id, "dimension": "ROWS", "startIndex": start - 1, "endIndex": end}}}
            for start, end in ranges  # descending, so earlier indexes stay valid
        ]
        ws.spreadsheet.batch_update({"requests": requests_body})

    def delete_old_rows(
        self,
        spreadsheet: Any,
        today: date,
        dry_run: bool,
        delete_applied: bool,
        log_path: str,
        max_age_days: int = MAX_AGE_DAYS,
    ) -> Dict[str, List[int]]:
        """Delete rows older than max_age_days from every tab. Returns {tab: [row numbers]} planned/deleted.

        Each row is appended to the CSV at log_path before it is deleted, and a tab is skipped
        if it changed between reading and deleting.
        """
        deleted: Dict[str, List[int]] = {}
        for tab, columns in CLEANUP_COLUMNS.items():
            try:
                ws = spreadsheet.worksheet(tab)
            except gspread.exceptions.WorksheetNotFound:
                continue
            values = ws.get_all_values(value_render_option="FORMULA", date_time_render_option="FORMATTED_STRING")
            targets = select_old_rows(values, columns, today, max_age_days, delete_applied)
            if not targets:
                continue
            if dry_run:
                deleted[tab] = [n for n, _ in targets]
                continue

            new_file = not os.path.exists(log_path)
            with open(log_path, "a", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                if new_file:
                    writer.writerow(["deleted_on", "tab", "row_number", "values..."])
                for row_number, row in targets:
                    writer.writerow([today.isoformat(), tab, row_number] + row)

            col_a = ws.col_values(1)
            if any(n - 1 >= len(col_a) or str(col_a[n - 1]).strip() != str(row[0]).strip() for n, row in targets):
                print(f"WARNING: '{tab}' changed while cleaning up; skipped deleting old rows this run.")
                continue
            self._delete_rows(ws, [n for n, _ in targets])
            deleted[tab] = [n for n, _ in targets]
            print(f"Deleted {len(targets)} row(s) older than {max_age_days} days from '{tab}' (backup: {log_path}).")
        return deleted

    def apply_plan(self, plan: SyncPlan, worksheets: Dict[str, Any], today: date) -> Dict[str, int]:
        result = Counter()

        # 1. Archive: verify -> copy to Archive -> verify again -> remove from source tab.
        moves_by_tab: Dict[str, List[ArchiveMove]] = defaultdict(list)
        for move in plan.archive:
            moves_by_tab[move.row.tab].append(move)
        for tab, moves in moves_by_tab.items():
            ws = worksheets[tab]
            verified = self._verified_rows(ws, moves)
            if not verified:
                continue
            ordered = [verified[r] for r in sorted(verified)]
            worksheets[ARCHIVE_TAB].append_rows(
                [archive_row(m, today) for m in ordered], value_input_option="USER_ENTERED", table_range="A1"
            )
            still_ok = self._verified_rows(ws, ordered)
            self._delete_rows(ws, list(still_ok))
            result["archived"] += len(still_ok)
            lost = len(ordered) - len(still_ok)
            if lost:
                print(f"WARNING: {lost} row(s) in '{tab}' changed during archiving; they were copied to Archive but left in place.")
            print(f"Archived {len(still_ok)} row(s) from '{tab}'.")

        # 2. Newer copies of jobs already in a tab: refresh job data, keep status and note.
        for update in plan.updates:
            ws = worksheets[update.row.tab]
            row = self._locate(ws, update.row.job_id, update.row.row_number)
            if row is None:
                print(f"Skipping update of '{update.row.job_id}' in '{update.row.tab}' (moved or Applied).")
                continue
            values = category_row(update.job)[: COL["scraped_date"] + 1]
            ws.update(values=[values], range_name=f"A{row}:H{row}", value_input_option="USER_ENTERED")
            result["updated"] += 1

        # 3. New jobs.
        appends_by_tab: Dict[str, List[Job]] = defaultdict(list)
        for new_row in plan.appends:
            appends_by_tab[new_row.tab].append(new_row.job)
        for tab, jobs in appends_by_tab.items():
            worksheets[tab].append_rows([category_row(j) for j in jobs], value_input_option="USER_ENTERED", table_range="A1")
            result[f"added:{tab}"] += len(jobs)
            print(f"Appended {len(jobs)} new job(s) to '{tab}'.")

        # 4. Exclusions.
        if plan.excluded and EXCLUDED_TAB in worksheets:
            worksheets[EXCLUDED_TAB].append_rows(
                [excluded_row(e) for e in plan.excluded], value_input_option="USER_ENTERED", table_range="A1"
            )
            result["excluded"] += len(plan.excluded)
        return dict(result)

    # ---- entry point --------------------------------------------------------------------------

    def run(self, dry_run: bool = False, report_dir: Optional[str] = None) -> SyncPlan:
        report_dir = report_dir or os.getenv("SYNC_REPORT_DIR", "sync_report")
        jobs = load_staged_jobs(self.db_path)
        print(f"Loaded {len(jobs)} staged job(s) from {self.db_path}.")
        spreadsheet = self._open()  # raises on failure, so the caller keeps the staging DB
        today = utc_now().date()

        delete_mode = os.getenv("OLD_JOBS_ACTION", "archive").split("#")[0].strip().lower() == "delete"
        deleted: Dict[str, List[int]] = {}
        if delete_mode:
            deleted = self.delete_old_rows(
                spreadsheet,
                today,
                dry_run=dry_run,
                delete_applied=env_flag("DELETE_APPLIED"),
                log_path=os.getenv("DELETED_JOBS_LOG", DELETED_JOBS_LOG_DEFAULT),
            )
            prefix = "[DRY RUN] would delete" if dry_run else "Deleted"
            print(f"{prefix} {sum(len(v) for v in deleted.values())} row(s) older than {MAX_AGE_DAYS} days: "
                  f"{ {tab: len(rows) for tab, rows in deleted.items()} }")

        state, worksheets = self.read_state(spreadsheet, create_missing=not dry_run)
        if dry_run and deleted:
            # Nothing was deleted for real; leave those rows out so the plan matches a real run.
            for tab, rows in state.tabs.items():
                gone = set(deleted.get(tab, []))
                state.tabs[tab] = [r for r in rows if r.row_number not in gone]
        plan = plan_sync(state, jobs, today, archive_old=not delete_mode)
        print_summary(plan, dry_run)

        if dry_run:
            write_report(plan, report_dir, today)
            print(f"DRY RUN: nothing was written. Full details in {os.path.abspath(report_dir)}/")
            return plan

        result = self.apply_plan(plan, worksheets, today)
        result["deleted_old"] = sum(len(v) for v in deleted.values())
        print(f"Sync result: {result}")
        self._send_telegram_alert(result, plan)
        return plan

    def _send_telegram_alert(self, result: Dict[str, int], plan: SyncPlan) -> None:
        if not self.bot_token or not self.chat_ids or self.bot_token.startswith("your_telegram_bot_token"):
            return
        added = {k.split(":", 1)[1]: v for k, v in result.items() if k.startswith("added:")}
        unique_new = len({a.job.job_id for a in plan.appends})
        if unique_new == 0 and not result.get("updated"):
            print("Sync completed with 0 new jobs. Skipping Telegram alert.")
            return

        text = (
            "📊 *RemoteYeah Sync Complete*\n\n"
            f"✅ *New jobs:* {unique_new}\n"
            f"🔁 *Refreshed duplicates:* {result.get('updated', 0)}\n"
            f"🗄 *Archived:* {result.get('archived', 0)}\n"
            f"🗑 *Deleted (older than {MAX_AGE_DAYS} days):* {result.get('deleted_old', 0)}\n"
            f"🚫 *Excluded:* {result.get('excluded', 0)}\n\n"
            "*Per tab:*\n"
        )
        for tab in CATEGORY_TABS:
            text += f"• `{tab}`: +{added.get(tab, 0)}\n"

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        for cid in self.chat_ids:
            try:
                requests.post(url, json={"chat_id": cid, "text": text, "parse_mode": "Markdown"}, timeout=10)
                print(f"Sent Telegram alert to chat_id: {cid}")
            except Exception as e:
                print(f"Failed to send Telegram alert to {cid}: {e}")


# --------------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------------


def print_summary(plan: SyncPlan, dry_run: bool) -> None:
    s = plan.summary()
    prefix = "[DRY RUN] would" if dry_run else "Will"
    print(f"{prefix} archive {sum(s['archive'].values())} row(s): {s['archive']}")
    for reason, count in sorted(s["archive_reasons"].items(), key=lambda kv: -kv[1]):
        print(f"    {count:5d}  {reason}")
    print(f"{prefix} refresh {sum(s['updates'].values())} older duplicate row(s): {s['updates']}")
    print(f"{prefix} add {sum(s['appends'].values())} row(s): {s['appends']}")
    print(f"{prefix} exclude {s['excluded']} job(s); already in sheet: {s['skipped_existing']}")
    for reason, count in sorted(s["excluded_reasons"].items(), key=lambda kv: -kv[1]):
        print(f"    {count:5d}  {reason}")


def write_report(plan: SyncPlan, report_dir: str, today: date) -> None:
    os.makedirs(report_dir, exist_ok=True)

    def dump(name: str, headers: List[str], rows: Iterable[List[Any]]) -> None:
        with open(os.path.join(report_dir, name), "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(headers)
            writer.writerows(rows)

    dump("archive.csv", ["row_number"] + ARCHIVE_HEADERS, ([m.row.row_number] + archive_row(m, today) for m in plan.archive))
    dump("excluded.csv", EXCLUDED_HEADERS, (excluded_row(e) for e in plan.excluded))
    dump("added.csv", ["tab"] + CATEGORY_HEADERS, ([a.tab] + category_row(a.job) for a in plan.appends))
    dump(
        "updated.csv",
        ["tab", "row_number", "old_job_id", "old_posted", "new_job_id", "new_posted"],
        (
            [u.row.tab, u.row.row_number, u.row.job_id, u.row.cell("posted_date"), u.job.job_id, u.job.posted_date]
            for u in plan.updates
        ),
    )


def main(argv: Optional[Sequence[str]] = None) -> None:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.getcwd(), ".env"))
    parser = argparse.ArgumentParser(description="Sync staged RemoteYeah jobs to Google Sheets (also archives stale rows).")
    parser.add_argument("--dry-run", action="store_true", help="Only print / write a CSV report; change nothing.")
    parser.add_argument("--db", default=None, help="Staging SQLite DB (default: jobs_temp.db)")
    parser.add_argument("--report-dir", default=None, help="Where the dry-run CSV report goes (default: ./sync_report).")
    args = parser.parse_args(argv)
    SyncManager(db_path=args.db).run(dry_run=args.dry_run, report_dir=args.report_dir)


if __name__ == "__main__":
    main()
