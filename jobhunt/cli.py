"""Command-line interface.

    python3 -m jobhunt run                    # crawl, append to sheet, show matches
    python3 -m jobhunt run --notify           # ...and send the status report
    python3 -m jobhunt run --track magento    # one track only
    python3 -m jobhunt run --all              # include already-seen jobs
    python3 -m jobhunt sheets --check         # verify Google Sheet access
    python3 -m jobhunt stats                  # what the database knows
    python3 -m jobhunt notify --test          # verify the Telegram wiring
    python3 -m jobhunt check-ats lever:acme   # test an ATS token
    python3 -m jobhunt reset                  # clear the dedupe index
    python3 -m jobhunt migrate                # import legacy seen_jobs.json
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from . import pipeline, preflight
from .config import PROJECT_ROOT, Settings
from .domain.tracks import TRACKS, resolve_track
from .exporters.google_sheets import GoogleSheetsSync
from .notifiers.telegram import TelegramNotifier
from .sources import build_ats_source, build_client
from .storage.repository import JobRepository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jobhunt",
        description="Multi-track job aggregator with durable duplicate suppression.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="crawl every source (default command)")
    run.add_argument("--all", action="store_true", dest="include_seen",
                     help="include jobs already in the database")
    run.add_argument("--track", help="magento | php | ai | devops")
    run.add_argument("--min-score", type=int, default=None)
    run.add_argument("--per-track", type=int, default=None, help="max results per track")
    run.add_argument("--max-age", type=int, default=None,
                     help="only jobs posted within N days (0 = no limit)")
    run.add_argument("--sort", default=None, choices=["smart", "date", "score"],
                     help="smart = match quality decayed by age (default)")
    run.add_argument("--region", default=None, choices=["us", "eu", "any"],
                     help="drop jobs locked to other regions")
    run.add_argument("--notify", action="store_true",
                     help="send the status report to Telegram")
    run.add_argument("--no-export", action="store_true", help="skip writing local files")
    run.add_argument("--no-sheet", action="store_true", help="skip the Google Sheet sync")

    notify = sub.add_parser("notify", help="Telegram diagnostics and manual sends")
    notify.add_argument("--test", action="store_true", help="send a test message")
    notify.add_argument("--verify", action="store_true", help="check the token only (getMe)")
    notify.add_argument("--send-csv", action="store_true",
                        help="manually attach output/jobs.csv (not part of the daily run)")

    sheets = sub.add_parser("sheets", help="Google Sheet diagnostics")
    sheets.add_argument("--check", action="store_true",
                        help="verify access and create the tab/header if needed")

    sub.add_parser("doctor", help="check the environment and every integration")

    sub.add_parser("stats", help="show what the database knows")

    check = sub.add_parser("check-ats", help="verify an ATS board token")
    check.add_argument("spec", help="provider:token, e.g. lever:acme")

    reset = sub.add_parser("reset", help="clear the stored job history")
    reset.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    sub.add_parser("migrate", help="import fingerprints from a legacy seen_jobs.json")

    return parser


def apply_overrides(settings: Settings, args: argparse.Namespace) -> Settings:
    for attr, value in (
        ("region", getattr(args, "region", None)),
        ("sort_mode", getattr(args, "sort", None)),
        ("min_score", getattr(args, "min_score", None)),
        ("per_track", getattr(args, "per_track", None)),
        ("max_age_days", getattr(args, "max_age", None)),
    ):
        if value is not None:
            setattr(settings, attr, value)
    return settings


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_run(settings: Settings, args: argparse.Namespace) -> int:
    track = None
    if args.track:
        track = resolve_track(args.track)
        if not track:
            print(f"Unknown track. Choose from: {', '.join(TRACKS)}", file=sys.stderr)
            return 2

    result = pipeline.run(
        settings,
        track=track,
        include_seen=args.include_seen,
        notify=args.notify,
        export=not args.no_export,
        sync_sheet=not args.no_sheet,
    )
    print(pipeline.format_console(result, settings))

    if result.sheet and result.sheet.enabled and not result.sheet.ok:
        return 1
    if result.notification and result.notification.failed:
        return 1
    return 0


def cmd_notify(settings: Settings, args: argparse.Namespace) -> int:
    notifier = TelegramNotifier(settings.telegram)

    if args.verify or not (args.test or args.send_csv):
        ok, detail = notifier.verify_bot()
        print(f"Bot token: {'OK — ' + detail if ok else 'FAILED — ' + detail}")
        chat_ids = settings.telegram.chat_ids
        print(f"Chat ids : {', '.join(chat_ids) if chat_ids else '(none set)'}")
        if not args.test and not args.send_csv:
            return 0 if ok and chat_ids else 1

    if args.test:
        report = notifier.send_test()
    else:
        csv_path = settings.output_dir / "jobs.csv"
        if not csv_path.exists():
            print(f"No CSV at {csv_path}. Run a crawl first.", file=sys.stderr)
            return 1
        report = notifier.send_document("<b>jobhunt</b> — manual CSV export", csv_path)

    if report.skipped_reason:
        print(f"Skipped — {report.skipped_reason}")
        return 1
    for delivery in report.results:
        print(f"  [{'ok' if delivery.ok else 'FAIL'}] chat {delivery.chat_id}: {delivery.detail}")
    return 0 if report.ok else 1


def cmd_sheets(settings: Settings, _args: argparse.Namespace) -> int:
    sync = GoogleSheetsSync(settings.sheets)

    if not settings.sheets.configured:
        print(f"Google Sheet: not configured — {settings.sheets.why_not()}")
        print("\nSee the 'Google Sheet setup' section of README.md.")
        return 1

    print(f"Spreadsheet : {settings.sheets.spreadsheet_id}")
    print(f"Tab         : {settings.sheets.sheet_name}")
    print(f"Credentials : {settings.sheets.credentials_file}")
    email = sync.service_account_email()
    if email:
        print(f"Service acct: {email}")

    status = sync.check()
    if not status.ok:
        print(f"\nAccess: FAILED — {status.error}")
        # Only suggest sharing when it's actually a permission problem;
        # on other errors it just sends you down the wrong path.
        if email and "permission" in status.error.lower():
            print(f"\nShare the sheet with {email} as an Editor.")
        return 1

    print(f"\nAccess: OK — '{status.spreadsheet_title}'")
    if status.created_tab:
        print(f"  Created tab '{status.sheet_name}'.")
    if status.wrote_header:
        print("  Wrote the header row.")
    print(f"  {status.url}")
    return 0


def cmd_stats(settings: Settings, _args: argparse.Namespace) -> int:
    with JobRepository(settings.db_path) as repo:
        summary = repo.summary()

    print(f"Database : {settings.db_path}")
    print(f"Jobs     : {summary['total_jobs']} known, {summary['notified']} notified")

    if summary["by_track"]:
        print("\nBy track:")
        for track, count in summary["by_track"].items():
            print(f"  {track:<18} {count:>5}")

    if summary["by_source"]:
        print("\nTop sources:")
        for source, count in summary["by_source"].items():
            print(f"  {source:<28} {count:>5}")

    if summary["recent_runs"]:
        print("\nRecent runs:")
        print(f"  {'started':<20} {'status':<8} {'raw':>6} {'match':>6} {'new':>5} {'dupe':>5}")
        for run in summary["recent_runs"]:
            started = (run["started_at"] or "")[:19].replace("T", " ")
            print(f"  {started:<20} {run['status']:<8} {run['raw_count']:>6} "
                  f"{run['matched_count']:>6} {run['new_count']:>5} {run['duplicate_count']:>5}")
            if run["error"]:
                print(f"      error: {run['error'][:90]}")
    return 0


def cmd_check_ats(settings: Settings, args: argparse.Namespace) -> int:
    client = build_client(settings)
    try:
        source = build_ats_source(client, args.spec)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        jobs = source.fetch()
    except Exception as exc:  # noqa: BLE001
        print(f"No — '{source.token}' is not a valid {source.provider} board "
              f"({type(exc).__name__}).")
        return 1
    finally:
        client.close()

    print(f"OK — '{source.token}' is a valid {source.provider} board with {len(jobs)} open jobs.")
    print(f"Add it to JOBHUNT_{source.provider.upper()} in .env, or to Settings in config.py.")
    return 0


def cmd_reset(settings: Settings, args: argparse.Namespace) -> int:
    if not args.yes:
        answer = input(f"Clear all stored jobs in {settings.db_path}? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1
    with JobRepository(settings.db_path) as repo:
        repo.reset()
    print("Job history cleared. The next run will treat everything as new.")
    return 0


def cmd_migrate(settings: Settings, _args: argparse.Namespace) -> int:
    candidates = [
        PROJECT_ROOT / "seen_jobs.json",
        PROJECT_ROOT / "legacy" / "seen_jobs.json",
        Path.cwd() / "seen_jobs.json",
    ]
    source = next((p for p in candidates if p.exists()), None)
    if not source:
        print("No seen_jobs.json found — nothing to migrate.")
        return 0

    with JobRepository(settings.db_path) as repo:
        imported = repo.import_legacy_seen(source)
    print(f"Imported {imported} fingerprints from {source} into {settings.db_path}.")
    print("Those postings will not be reported as new.")
    return 0


def cmd_doctor(settings: Settings, _args: argparse.Namespace) -> int:
    """One command to answer 'is this box configured correctly?'"""
    failures = 0

    print("── Environment " + "─" * 46)
    print(preflight.report())
    problems = preflight.check(strict=False)
    for problem in problems:
        print(f"  PROBLEM: {problem}")
    failures += len(problems)

    print("\n── Paths " + "─" * 52)
    for label, path in (("database", settings.db_path),
                        ("output", settings.output_dir),
                        ("logs", settings.log_dir)):
        parent = path if path.is_dir() else path.parent
        writable = os.access(parent, os.W_OK) if parent.exists() else False
        mark = "ok" if writable else "NOT WRITABLE"
        print(f"  {label:<10} {path}  [{mark}]")
        failures += 0 if writable else 1

    print("\n── Telegram " + "─" * 49)
    if not settings.telegram.configured:
        print("  not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_IDS)")
        failures += 1
    else:
        ok, detail = TelegramNotifier(settings.telegram).verify_bot()
        print(f"  token   {'OK — ' + detail if ok else 'FAILED — ' + detail}")
        print(f"  chats   {', '.join(settings.telegram.chat_ids)}")
        failures += 0 if ok else 1

    print("\n── Google Sheet " + "─" * 45)
    if not settings.sheets.configured:
        print(f"  not configured — {settings.sheets.why_not()}")
        failures += 1
    else:
        sync = GoogleSheetsSync(settings.sheets)
        status = sync.check()
        if status.ok:
            print(f"  access  OK — '{status.spreadsheet_title}' / tab '{status.sheet_name}'")
        else:
            print(f"  access  FAILED — {status.error}")
            print(f"  share the sheet with {sync.service_account_email()} as Editor")
            failures += 1

    print("\n── Database " + "─" * 49)
    try:
        with JobRepository(settings.db_path) as repo:
            summary = repo.summary()
        print(f"  {summary['total_jobs']} jobs known, {len(summary['recent_runs'])} runs recorded")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED — {type(exc).__name__}: {exc}")
        failures += 1

    print()
    print("All checks passed." if failures == 0 else f"{failures} problem(s) found.")
    return 0 if failures == 0 else 1


COMMANDS = {
    "run": cmd_run,
    "notify": cmd_notify,
    "sheets": cmd_sheets,
    "doctor": cmd_doctor,
    "stats": cmd_stats,
    "check-ats": cmd_check_ats,
    "reset": cmd_reset,
    "migrate": cmd_migrate,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)

    # `python3 -m jobhunt` with no subcommand behaves like `run`, matching the
    # old script's zero-argument usage.
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "-v", "--verbose")):
        argv = ["run", *argv]

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
    )

    # `doctor` reports problems itself; everything else refuses to start.
    preflight.check(strict=args.command != "doctor")

    settings = apply_overrides(Settings.load(), args)
    handler = COMMANDS.get(args.command or "run")
    if not handler:
        parser.print_help()
        return 2

    try:
        return handler(settings, args)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
