"""Sync planning + applying against an in-memory fake of gspread."""
import re
from datetime import date
from typing import Any, Dict, List

import gspread

from remoteyeah.filters import Job
from remoteyeah.sync_manager import (
    AGE_FORMULA,
    ARCHIVE_HEADERS,
    ARCHIVE_TAB,
    CATEGORY_HEADERS,
    EXCLUDED_HEADERS,
    EXCLUDED_TAB,
    SyncManager,
    plan_sync,
)

TODAY = date(2026, 11, 19)
FRESH = "2026-11-10"
OLD = "2026-08-01"


# --------------------------------------------------------------------------- fake gspread


class FakeWorksheet:
    _next_id = 1

    def __init__(self, spreadsheet: "FakeSpreadsheet", title: str, rows: List[List[Any]]):
        self.spreadsheet = spreadsheet
        self.title = title
        self.rows = [list(r) for r in rows]
        self.id = FakeWorksheet._next_id
        FakeWorksheet._next_id += 1
        self.extra_grid_rows = 50

    @property
    def row_count(self) -> int:
        return len(self.rows) + self.extra_grid_rows

    def get_all_values(self, **_: Any) -> List[List[Any]]:
        return [list(r) for r in self.rows]

    def col_values(self, col: int) -> List[Any]:
        values = [r[col - 1] if len(r) >= col else "" for r in self.rows]
        while values and values[-1] == "":
            values.pop()
        return values

    def batch_get(self, ranges: List[str]) -> List[List[List[Any]]]:
        out = []
        for rng in ranges:
            col = ord(rng[0]) - 64
            out.append([[v] if v != "" else [] for v in self.col_values(col)])
        return out

    def append_rows(self, rows: List[List[Any]], **_: Any) -> None:
        self.rows.extend([list(r) for r in rows])

    def update(self, values: List[List[Any]], range_name: str, **_: Any) -> None:
        match = re.match(r"([A-Z])(\d+)(?::([A-Z])(\d+))?", range_name)
        col, row = ord(match.group(1)) - 65, int(match.group(2)) - 1
        while len(self.rows) <= row:
            self.rows.append([])
        target = self.rows[row]
        for offset, value in enumerate(values[0]):
            while len(target) <= col + offset:
                target.append("")
            target[col + offset] = value

    def add_rows(self, n: int) -> None:
        self.extra_grid_rows += n

    def freeze(self, rows: int) -> None:
        pass

    def find_row(self, job_id: str) -> List[Any]:
        return next(r for r in self.rows if r and r[0] == job_id)

    def ids(self) -> List[str]:
        return [r[0] for r in self.rows[1:]]


class FakeSpreadsheet:
    def __init__(self, tabs: Dict[str, List[List[Any]]]):
        self.tabs = {title: FakeWorksheet(self, title, rows) for title, rows in tabs.items()}

    def worksheet(self, title: str) -> FakeWorksheet:
        if title not in self.tabs:
            raise gspread.exceptions.WorksheetNotFound(title)
        return self.tabs[title]

    def worksheets(self) -> List[FakeWorksheet]:
        return list(self.tabs.values())

    def add_worksheet(self, title: str, rows: int, cols: int) -> FakeWorksheet:
        self.tabs[title] = FakeWorksheet(self, title, [])
        return self.tabs[title]

    def batch_update(self, body: Dict[str, Any]) -> None:
        for request in body["requests"]:
            rng = request["deleteDimension"]["range"]
            ws = next(w for w in self.tabs.values() if w.id == rng["sheetId"])
            del ws.rows[rng["startIndex"]:rng["endIndex"]]


# --------------------------------------------------------------------------- helpers


def row(job_id, title="Remote DevOps Engineer", company="Acme", posted=FRESH, status="Not Applied", note=""):
    return [job_id, title, company, posted, "=IF(D2...)", f"https://remoteyeah.com/jobs/{job_id}", "AWS", "2026-08-01", status, note]


def staged(job_id, title="Remote DevOps Engineer", company="Acme", posted=date(2026, 11, 15), **kwargs) -> Job:
    defaults = dict(
        job_url=f"https://remoteyeah.com/jobs/{job_id}",
        locations=["United States"],
        location_type="TELECOMMUTE",
        employment_types=["FULL_TIME"],
        description="Automate infrastructure.",
        skills=["AWS"],
        tags=["AWS"],
        scraped_date="2026-11-19",
    )
    defaults.update(kwargs)
    return Job(job_id=job_id, title=title, company=company, posted_date=posted, **defaults)


def run_sync(spreadsheet: FakeSpreadsheet, jobs: List[Job], dry_run: bool = False):
    manager = SyncManager(db_path="/nonexistent.db")
    state, worksheets = manager.read_state(spreadsheet, create_missing=not dry_run)
    plan = plan_sync(state, jobs, TODAY)
    result = {} if dry_run else manager.apply_plan(plan, worksheets, TODAY)
    return plan, result


def sheet(**tabs) -> FakeSpreadsheet:
    data = {"Magento": [CATEGORY_HEADERS], "PHP/Laravel": [CATEGORY_HEADERS], "DevOps": [CATEGORY_HEADERS], "AI": [CATEGORY_HEADERS]}
    for name, rows in tabs.items():
        data[{"PHP": "PHP/Laravel"}.get(name, name)] = [CATEGORY_HEADERS] + rows
    return FakeSpreadsheet(data)


# --------------------------------------------------------------------------- archive


def test_old_rows_move_to_archive_but_applied_rows_never_move():
    ss = sheet(DevOps=[
        row("old-not-applied", title="Remote A", posted=OLD),
        row("old-applied", title="Remote B", posted=OLD, status="Applied"),
        row("old-applied-spaces", title="Remote C", posted=OLD, status=" applied "),
        row("fresh", title="Remote D", posted=FRESH),
        row("old-rejected", title="Remote E", posted=OLD, status="Rejected", note="keep my note"),
    ])
    plan, result = run_sync(ss, [])

    devops = ss.tabs["DevOps"]
    assert devops.ids() == ["old-applied", "old-applied-spaces", "fresh"]
    assert devops.find_row("old-applied") == row("old-applied", title="Remote B", posted=OLD, status="Applied")

    archive = ss.tabs[ARCHIVE_TAB]
    assert archive.rows[0] == ARCHIVE_HEADERS
    archived = {r[0]: r for r in archive.rows[1:]}
    assert set(archived) == {"old-not-applied", "old-rejected"}
    rejected = archived["old-rejected"]
    assert rejected[:4] == ["old-rejected", "Remote E", "Acme", OLD]
    assert rejected[4] == AGE_FORMULA  # row-independent formula, not the stale D{n} one
    assert rejected[8:10] == ["Rejected", "keep my note"]
    assert rejected[10:12] == ["DevOps", "2026-11-19"]
    assert rejected[12] == "Older than 30 days (posted 2026-08-01)"
    assert result["archived"] == 2


def test_existing_duplicates_keep_newest_and_never_touch_applied():
    ss = sheet(
        DevOps=[
            row("dup", posted="2026-11-01"),
            row("dup-2", posted="2026-11-12"),
            row("dup-3", posted="2026-11-05"),
        ],
        Magento=[
            row("mag", title="Remote Magento Dev", posted="2026-11-15"),
            row("mag-2", title="Remote Magento Dev", posted="2026-11-01", status="Applied"),
            row("mag-3", title="Remote Magento Dev", posted="2026-11-02", status="Applied"),
        ],
    )
    plan, _ = run_sync(ss, [])
    assert ss.tabs["DevOps"].ids() == ["dup-2"]
    assert ss.tabs["Magento"].ids() == ["mag-2", "mag-3"]
    reasons = {r[0]: r[12] for r in ss.tabs[ARCHIVE_TAB].rows[1:]}
    assert reasons["dup"] == "Duplicate of newer dup-2"
    assert reasons["mag"] == "Duplicate of applied job mag-2"


def test_row_marked_applied_after_planning_is_not_moved():
    ss = sheet(DevOps=[row("a", title="Remote A", posted=OLD), row("b", title="Remote B", posted=OLD)])
    manager = SyncManager(db_path="/nonexistent.db")
    state, worksheets = manager.read_state(ss, create_missing=True)
    plan = plan_sync(state, [], TODAY)
    assert len(plan.archive) == 2

    ss.tabs["DevOps"].find_row("b")[8] = "Applied"  # user edits the sheet mid-run
    ss.tabs["DevOps"].rows.insert(1, row("inserted", title="Remote Z"))  # ...and inserts a row
    manager.apply_plan(plan, worksheets, TODAY)

    assert ss.tabs["DevOps"].ids() == ["inserted", "b"]
    assert [r[0] for r in ss.tabs[ARCHIVE_TAB].rows[1:]] == ["a"]


def test_keeps_a_spare_row_when_archiving_everything():
    ss = sheet(AI=[row("x", posted=OLD)])
    ss.tabs["AI"].extra_grid_rows = 0
    run_sync(ss, [])
    assert ss.tabs["AI"].ids() == []
    assert ss.tabs["AI"].row_count >= 2


# --------------------------------------------------------------------------- new jobs


def test_new_jobs_filtered_deduplicated_and_routed():
    ss = sheet(DevOps=[row("already-there", title="Remote Other")])
    jobs = [
        staged("remote-devops-engineer-acme-7", posted=date(2026, 11, 1)),
        staged("remote-devops-engineer-acme-14", posted=date(2026, 11, 15)),  # newest copy wins
        staged("latam", title="Remote DevOps Engineer - LATAM", company="B", locations=["Latin America"]),
        staged("w2", company="C", description="This is a W2 position."),
        staged("russian", company="D", description="Fluent Russian required."),
        staged("stale", company="E", posted=date(2026, 9, 1)),
        staged("nodate", company="F", posted=None),
        staged("not-a-category", title="Remote Rails Engineer", company="G", skills=["Ruby"]),
        staged("already-there", title="Remote Other"),
    ]
    plan, result = run_sync(ss, jobs)

    assert ss.tabs["DevOps"].ids() == ["already-there", "remote-devops-engineer-acme-14"]
    added = ss.tabs["DevOps"].find_row("remote-devops-engineer-acme-14")
    assert added[3] == "2026-11-15" and added[4] == AGE_FORMULA and added[8] == "Not Applied"

    excluded = {r[0]: r[7] for r in ss.tabs[EXCLUDED_TAB].rows[1:]}
    assert ss.tabs[EXCLUDED_TAB].rows[0] == EXCLUDED_HEADERS
    assert excluded["remote-devops-engineer-acme-7"] == "Duplicate of newer copy remote-devops-engineer-acme-14"
    assert excluded["latam"].startswith("Location restricted to: Latin America")
    assert excluded["w2"].startswith("W2")
    assert excluded["russian"].startswith("Requires Russian")
    assert excluded["stale"] == "Posted 79 days ago (more than 30)"
    assert excluded["nodate"] == "Posted date unknown"
    assert excluded["not-a-category"] == "No matching category (title/skills)"
    assert "already-there" not in excluded
    assert plan.skipped_existing == 1


def test_newer_copy_refreshes_existing_row_and_keeps_status_and_note():
    ss = sheet(DevOps=[row("job", posted="2026-11-01", status="Saved", note="call Tuesday")])
    run_sync(ss, [staged("job-2", posted=date(2026, 11, 15))])
    rows = ss.tabs["DevOps"].rows[1:]
    assert len(rows) == 1
    assert rows[0][0] == "job-2" and rows[0][3] == "2026-11-15"
    assert rows[0][8:10] == ["Saved", "call Tuesday"]


def test_older_or_same_copy_of_existing_row_is_excluded():
    ss = sheet(DevOps=[row("job-5", posted="2026-11-15")])
    run_sync(ss, [staged("job-3", posted=date(2026, 11, 10))])
    assert ss.tabs["DevOps"].ids() == ["job-5"]
    assert ss.tabs[EXCLUDED_TAB].rows[1][7] == "Duplicate of job-5 already in DevOps"


def test_copy_of_applied_job_is_never_added_or_changed():
    applied = row("job", posted="2026-11-01", status="Applied")
    ss = sheet(DevOps=[applied])
    run_sync(ss, [staged("job-9", posted=date(2026, 11, 18))])
    assert ss.tabs["DevOps"].rows[1:] == [applied]
    assert ss.tabs[EXCLUDED_TAB].rows[1][7] == "Already applied: job in DevOps"


def test_ids_in_archive_or_excluded_are_not_reprocessed():
    ss = sheet()
    ss.tabs[ARCHIVE_TAB] = FakeWorksheet(ss, ARCHIVE_TAB, [ARCHIVE_HEADERS, row("archived-id")])
    ss.tabs[EXCLUDED_TAB] = FakeWorksheet(ss, EXCLUDED_TAB, [EXCLUDED_HEADERS, ["excluded-id"]])
    plan, _ = run_sync(ss, [staged("archived-id"), staged("excluded-id", company="Z")])
    assert plan.skipped_existing == 2 and not plan.appends and not plan.excluded


def test_formula_injection_in_scraped_text_is_neutralised():
    ss = sheet()
    run_sync(ss, [staged("evil", title="=IMPORTXML(\"x\") DevOps", company="+Acme")])
    added = ss.tabs["DevOps"].find_row("evil")
    assert added[1].startswith("'=") and added[2] == "'+Acme"


def test_dry_run_writes_nothing():
    ss = sheet(DevOps=[row("old", posted=OLD)])
    before = {t: [list(r) for r in ws.rows] for t, ws in ss.tabs.items()}
    plan, _ = run_sync(ss, [staged("new")], dry_run=True)
    assert len(plan.archive) == 1 and len(plan.appends) == 1
    assert {t: ws.rows for t, ws in ss.tabs.items()} == before
    assert ARCHIVE_TAB not in ss.tabs
