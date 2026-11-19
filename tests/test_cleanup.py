"""OLD_JOBS_ACTION=delete: jobs older than 30 days are deleted (with a CSV backup) instead of archived."""
import csv
from datetime import date

from test_sync import OLD, TODAY, FakeWorksheet, row, sheet, staged

from remoteyeah import sync_manager
from remoteyeah.sync_manager import (
    ARCHIVE_HEADERS,
    ARCHIVE_TAB,
    CLEANUP_COLUMNS,
    EXCLUDED_HEADERS,
    EXCLUDED_TAB,
    SyncManager,
    select_old_rows,
)


def excluded(job_id, posted="", scraped="2026-11-19"):
    return [job_id, "Remote X", "Acme", posted, "", "", "", "reason", scraped]


def test_select_old_rows():
    values = [
        ["header"],
        row("old", posted=OLD),
        row("fresh", posted="2026-11-10"),
        row("no-date", posted="")[:7] + ["", "Not Applied", ""],  # no posted or scraped date
        row("old-applied", posted=OLD, status="Applied"),
        ["", "blank id row"],
    ]
    cols = CLEANUP_COLUMNS["DevOps"]
    assert [r[1][0] for r in select_old_rows(values, cols, TODAY)] == ["old"]
    assert [r[1][0] for r in select_old_rows(values, cols, TODAY, delete_applied=True)] == ["old", "old-applied"]
    # Excluded rows without a posted date fall back to scraped_date.
    exc = [EXCLUDED_HEADERS, excluded("a", scraped="2026-09-01"), excluded("b", scraped="2026-11-18"), excluded("c", posted=OLD)]
    assert [r[1][0] for r in select_old_rows(exc, CLEANUP_COLUMNS[EXCLUDED_TAB], TODAY)] == ["a", "c"]


def make_sheet():
    ss = sheet(DevOps=[
        row("old", title="Remote A", posted=OLD),
        row("fresh", title="Remote B", posted="2026-11-10"),
        row("old-applied", title="Remote C", posted=OLD, status="Applied"),
    ])
    ss.tabs[ARCHIVE_TAB] = FakeWorksheet(ss, ARCHIVE_TAB, [ARCHIVE_HEADERS, row("arch-old", posted=OLD) + ["DevOps", "2026-11-19", "x"],
                                                           row("arch-new", posted="2026-11-15") + ["DevOps", "2026-11-19", "x"]])
    ss.tabs[EXCLUDED_TAB] = FakeWorksheet(ss, EXCLUDED_TAB, [EXCLUDED_HEADERS, excluded("exc-old", posted=OLD), excluded("exc-new", posted="2026-11-18")])
    return ss


def test_delete_old_rows_keeps_applied_by_default_and_writes_backup(tmp_path):
    ss = make_sheet()
    log = tmp_path / "deleted_jobs.csv"
    deleted = SyncManager(db_path="/nonexistent.db").delete_old_rows(ss, TODAY, dry_run=False, delete_applied=False, log_path=str(log))

    assert ss.tabs["DevOps"].ids() == ["fresh", "old-applied"]
    assert ss.tabs[ARCHIVE_TAB].ids() == ["arch-new"]
    assert ss.tabs[EXCLUDED_TAB].ids() == ["exc-new"]
    assert {tab: len(rows) for tab, rows in deleted.items()} == {"DevOps": 1, ARCHIVE_TAB: 1, EXCLUDED_TAB: 1}

    backup = list(csv.reader(open(log, encoding="utf-8")))
    assert backup[0][:3] == ["deleted_on", "tab", "row_number"]
    assert {(r[1], r[3]) for r in backup[1:]} == {("DevOps", "old"), (ARCHIVE_TAB, "arch-old"), (EXCLUDED_TAB, "exc-old")}


def test_delete_old_rows_can_include_applied(tmp_path):
    ss = make_sheet()
    SyncManager(db_path="/nonexistent.db").delete_old_rows(ss, TODAY, dry_run=False, delete_applied=True, log_path=str(tmp_path / "log.csv"))
    assert ss.tabs["DevOps"].ids() == ["fresh"]


def test_delete_old_rows_dry_run_changes_nothing(tmp_path):
    ss = make_sheet()
    before = {t: [list(r) for r in ws.rows] for t, ws in ss.tabs.items()}
    log = tmp_path / "log.csv"
    deleted = SyncManager(db_path="/nonexistent.db").delete_old_rows(ss, TODAY, dry_run=True, delete_applied=True, log_path=str(log))
    assert sum(len(v) for v in deleted.values()) == 4
    assert {t: ws.rows for t, ws in ss.tabs.items()} == before
    assert not log.exists()


def test_run_in_delete_mode_deletes_old_rows_instead_of_archiving(tmp_path, monkeypatch):
    ss = sheet(DevOps=[
        row("old", title="Remote A", posted=OLD),
        row("dup", title="Remote B", posted="2026-11-01"),
        row("dup-2", title="Remote B", posted="2026-11-12"),
    ])
    monkeypatch.setenv("OLD_JOBS_ACTION", "delete")
    monkeypatch.setenv("DELETED_JOBS_LOG", str(tmp_path / "deleted.csv"))
    monkeypatch.delenv("DELETE_APPLIED", raising=False)
    monkeypatch.setattr(SyncManager, "_open", lambda self: ss)
    monkeypatch.setattr(sync_manager, "utc_now", lambda: __import__("datetime").datetime(2026, 11, 19, 12, 0))
    monkeypatch.setattr(sync_manager, "load_staged_jobs", lambda path: [staged("new", title="Remote New DevOps", posted=date(2026, 11, 18))])

    SyncManager(db_path="/nonexistent.db").run()

    assert ss.tabs["DevOps"].ids() == ["dup-2", "new"]
    archived = {r[0]: r[12] for r in ss.tabs[ARCHIVE_TAB].rows[1:]}
    assert archived == {"dup": "Duplicate of newer dup-2"}  # old row deleted, not archived
    assert "old" in (tmp_path / "deleted.csv").read_text()


def test_run_dry_run_in_delete_mode_writes_nothing(tmp_path, monkeypatch):
    ss = sheet(DevOps=[row("old", posted=OLD)])
    monkeypatch.setenv("OLD_JOBS_ACTION", "delete")
    monkeypatch.setenv("DELETED_JOBS_LOG", str(tmp_path / "deleted.csv"))
    monkeypatch.setattr(SyncManager, "_open", lambda self: ss)
    monkeypatch.setattr(sync_manager, "load_staged_jobs", lambda path: [])
    plan = SyncManager(db_path="/nonexistent.db").run(dry_run=True, report_dir=str(tmp_path / "report"))
    assert ss.tabs["DevOps"].ids() == ["old"]
    assert not plan.archive  # the old row is reported as a deletion, not as an archive move
    assert not (tmp_path / "deleted.csv").exists()


def test_default_mode_still_archives(monkeypatch, tmp_path):
    ss = sheet(DevOps=[row("old", posted=OLD)])
    monkeypatch.delenv("OLD_JOBS_ACTION", raising=False)
    monkeypatch.setattr(SyncManager, "_open", lambda self: ss)
    monkeypatch.setattr(sync_manager, "load_staged_jobs", lambda path: [])
    SyncManager(db_path="/nonexistent.db").run()
    assert ss.tabs["DevOps"].ids() == []
    assert [r[0] for r in ss.tabs[ARCHIVE_TAB].rows[1:]] == ["old"]
