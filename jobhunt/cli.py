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
from .sources import build_ats_source, build_client, skipped_sources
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
    run.add_argument("--remote", default=None,
                     help="comma-separated remote policies to keep, e.g. remote,hybrid")
    run.add_argument("--sort", default=None, choices=["smart", "date", "score"],
                     help="smart = match quality decayed by age (default)")
    run.add_argument("--region", default=None, choices=["us", "eu", "any"],
                     help="drop jobs locked to other regions")
    run.add_argument("--notify", action="store_true",
                     help="send the status report to Telegram")
    run.add_argument("--no-export", action="store_true", help="skip writing local files")
    run.add_argument("--no-sheet", action="store_true", help="skip the Google Sheet sync")
    run.add_argument("--no-strict-filters", action="store_true",
                     help="disable strict language/W2/hybrid/state filters")
    run.add_argument("--providers", default=None,
                     help="only these third-party providers this run, comma-separated")
    run.add_argument("--free-only", action="store_true",
                     help="skip every paid provider; free scrapers only")

    notify = sub.add_parser("notify", help="Telegram diagnostics and manual sends")
    notify.add_argument("--test", action="store_true", help="send a test message")
    notify.add_argument("--verify", action="store_true", help="check the token only (getMe)")
    notify.add_argument("--send-csv", action="store_true",
                        help="manually attach output/jobs.csv (not part of the daily run)")

    sheets = sub.add_parser("sheets", help="Google Sheet diagnostics and styling")
    sheets.add_argument("--check", action="store_true",
                        help="verify access and create the tab/header if needed")
    sheets.add_argument("--style", action="store_true",
                        help="apply visual formatting, tab colors, and styling across all tabs")

    sub.add_parser("doctor", help="check the environment and every integration")

    sub.add_parser("sources", help="list every board and whether it will run")

    providers = sub.add_parser("providers",
                               help="third-party providers: config and budgets")
    providers.add_argument("--dry-run", action="store_true",
                           help="show the request each enabled provider would "
                                "send, and spend nothing")

    llm = sub.add_parser("llm", help="the optional OpenRouter layer")
    llm.add_argument("--estimate", action="store_true",
                     help="dry-run cost of one crawl; sends nothing, needs no key")
    llm.add_argument("--compare", type=int, metavar="N", default=0,
                     help="classify N stage-one survivors and show keyword vs LLM")
    llm.add_argument("--status", action="store_true",
                     help="configuration, cache size and recent spend")
    llm.add_argument("--models", action="store_true",
                     help="price the estimate against a few cheap models")
    llm.add_argument("--fit-report", action="store_true",
                     help="fit-score distribution and the top 10, over one crawl")
    llm.add_argument("--cover-note", metavar="JOB_ID", default="",
                     help="draft a cover note for one job (fingerprint or URL "
                          "fragment); prints to stdout, never to the sheet")
    llm.add_argument("--limit", type=int, default=0,
                     help="cap how many jobs --fit-report scores")

    ats = sub.add_parser("ats", help="ATS boards found by the harvester")
    ats.add_argument("--all", action="store_true", dest="include_retired",
                     help="include retired boards")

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

    remote = getattr(args, "remote", None)
    if remote is not None:
        settings.remote_only = {v.strip().lower() for v in remote.split(",") if v.strip()}

    providers = getattr(args, "providers", None)
    if providers is not None:
        settings.only_providers = [p.strip() for p in providers.split(",") if p.strip()]
    if getattr(args, "free_only", False):
        settings.free_only = True
    if getattr(args, "no_strict_filters", False):
        settings.strict_filters = False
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

    if any(s.enabled and not s.ok for s in result.sheets):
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


def cmd_sheets(settings: Settings, args: argparse.Namespace) -> int:
    sync = GoogleSheetsSync(settings.sheets)

    if not settings.sheets.configured:
        print(f"Google Sheet: not configured — {settings.sheets.why_not()}")
        print("\nSee the 'Google Sheet setup' section of README.md.")
        return 1

    print(f"Spreadsheet : {settings.sheets.spreadsheet_id}")
    print(f"Credentials : {settings.sheets.credentials_file}")
    email = sync.service_account_email()
    if email:
        print(f"Service acct: {email}")

    if getattr(args, "style", False):
        print("\nApplying visual styling and themes across all tabs...")
        try:
            styled = sync.apply_styles()
            if styled:
                print(f"Successfully styled {len(styled)} tab(s): {', '.join(styled.keys())}")
                print(f"  {sync.spreadsheet_url()}")
                return 0
            print("No tabs found to style.")
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"Failed to style sheets: {exc}")
            return 1

    statuses = sync.check()
    failed = [s for s in statuses if s.enabled and not s.ok]

    if failed:
        print(f"\nAccess: FAILED — {failed[0].error}")
        if email and "permission" in failed[0].error.lower():
            print(f"\nShare the sheet with {email} as an Editor.")
        return 1

    # If none were enabled, it's an unconfigured state.
    if not any(s.enabled for s in statuses):
        reason = statuses[0].skipped_reason if statuses else "unknown"
        print(f"\nAccess: FAILED — {reason}")
        return 1

    enabled = [s for s in statuses if s.enabled]
    print(f"\nAccess: OK — '{enabled[0].spreadsheet_title}'")
    for s in enabled:
        print(f"\n  Tab: {s.sheet_name}")
        if s.created_tab:
            print(f"    Created tab '{s.sheet_name}'.")
        if s.backup_path:
            print(f"    Backed up the sheet as it was to {s.backup_path}")
        if s.migrated_rows:
            print(f"    Migrated {s.migrated_rows} rows onto the current columns.")
        if s.wrote_header:
            print("    Wrote the header row.")
    print(f"\n  {enabled[0].url}")
    return 0


def cmd_sources(settings: Settings, _args: argparse.Namespace) -> int:
    """What will and won't run tonight, and why."""
    from .sources import BOARDS, enabled

    reasons = dict(skipped_sources(settings))
    print(f"{'slug':<16} {'board':<22} status")
    for slug, board in BOARDS.items():
        status = "on" if slug not in reasons else f"off — {reasons[slug]}"
        print(f"  {slug:<14} {board.name:<22} {status}")

    print("\nATS boards configured by hand:")
    ats = (
        ("greenhouse", settings.greenhouse_companies),
        ("lever", settings.lever_companies),
        ("ashby", settings.ashby_companies),
        ("workable", settings.workable_companies),
        ("smartrecruiters", settings.smartrecruiters_companies),
        ("recruitee", settings.recruitee_companies),
        ("personio", settings.personio_companies),
    )
    for provider, tokens in ats:
        print(f"  {provider:<16} {', '.join(tokens) if tokens else '(none)'}")

    with JobRepository(settings.db_path) as repo:
        discovered = repo.active_ats_boards()
    print(f"\nATS boards discovered automatically: {len(discovered)} active "
          f"(discovery {'on' if settings.ats_discovery else 'off'})")

    if not enabled("reddit", settings):
        print("\nToggle boards with JOBHUNT_SOURCES / JOBHUNT_DISABLE_SOURCES in .env.")
    return 0


def cmd_providers(settings: Settings, _args: argparse.Namespace) -> int:
    """What is configured, what it may spend, and what it has spent."""
    from .providers import REGISTRY, load_providers
    from .providers.budget import BudgetLedger

    configs, note = load_providers(settings.providers_file)
    print(f"Config: {settings.providers_file}")
    if note:
        print(f"        {note}")
    if not configs:
        print("\nNo providers configured. The crawler runs without them.")
        return 0

    with JobRepository(settings.db_path) as repo:
        ledger = BudgetLedger(repo)
        print(f"\n  {'provider':<16} {'state':<34} {'monthly':>8} {'used':>6} "
              f"{'/run':>5} {'prio':>5}")
        for config in configs:
            state = "ready" if config.configured else config.why_not()
            if config.name not in REGISTRY:
                state = "NO ADAPTER REGISTERED"
            usage = ledger.report(config)
            print(f"  {config.name:<16} {state[:34]:<34} "
                  f"{config.monthly_budget or '-':>8} {usage['used']:>6} "
                  f"{config.max_credits_per_run or '-':>5} {config.priority:>5}")

        if getattr(_args, "dry_run", False):
            _providers_dry_run(configs, ledger)
        rows = repo.provider_usage_rows()
    if rows:
        print(f"\n  {'month':<10} {'provider':<16} {'credits':>8} {'requests':>9}")
        for row in rows:
            print(f"  {row['month']:<10} {row['provider']:<16} "
                  f"{row['credits']:>8} {row['requests']:>9}")

    print("\nKeys are read from the environment only, never from providers.yaml.")
    return 0


def _providers_dry_run(configs, ledger) -> None:
    """Print the exact call each provider would make. Sends nothing.

    The point of this command is that a free tier is easy to burn by
    accident: 200 credits is one careless `limit` away from gone.
    """
    from .providers import REGISTRY

    class Recorder:
        """A client that captures the request instead of making it."""
        timeout = 25

        def __init__(self):
            self.captured = None
            self.session = self

        def post(self, url, **kwargs):
            self.captured = ("POST", url, kwargs)
            raise _StopDryRun()

        def get(self, url, **kwargs):
            self.captured = ("GET", url, kwargs)
            raise _StopDryRun()

    print("\n── Dry run " + "─" * 50)
    for config in configs:
        if not config.configured:
            continue
        allowance, reason = ledger.allowance(config)
        print(f"\n  {config.name}: allowance {allowance} credit(s)"
              + (f" — {reason}" if reason else ""))
        if allowance <= 0:
            continue
        provider_class = REGISTRY.get(config.name)
        if provider_class is None:
            print("    no adapter registered")
            continue

        recorder = Recorder()
        try:
            provider_class(config, recorder).fetch(allowance)
        except _StopDryRun:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f"    would fail before sending: {type(exc).__name__}: {exc}")
            continue

        if not recorder.captured:
            print("    made no request")
            continue
        method, url, kwargs = recorder.captured
        print(f"    {method} {url}")
        headers = {k: ("***redacted***" if k.lower() in
                       ("authorization", "x-api-key", "x-rapidapi-key")
                       else v) for k, v in (kwargs.get("headers") or {}).items()}
        print(f"    headers {headers}")
        body = kwargs.get("json") if kwargs.get("json") is not None else kwargs.get("params")
        print(f"    body    {body}")


class _StopDryRun(Exception):
    """Raised to unwind out of a provider once its request is captured."""


def cmd_ats(settings: Settings, args: argparse.Namespace) -> int:
    with JobRepository(settings.db_path) as repo:
        rows = repo.ats_board_rows()

    if not args.include_retired:
        rows = [row for row in rows if row["status"] == "active"]
    if not rows:
        print("No ATS boards discovered yet. Run a crawl.")
        return 0

    print(f"  {'provider':<16} {'token':<28} {'matches':>7}  {'status':<8} first seen")
    for row in rows:
        print(f"  {row['provider']:<16} {row['token'][:28]:<28} "
              f"{row['matches_produced']:>7}  {row['status']:<8} {row['first_seen'][:10]}")
    print(f"\n{len(rows)} board(s). Boards with no scored match after "
          f"{settings.ats_retire_after_days} days stop being polled.")
    return 0


CHEAP_MODELS = (
    "google/gemini-2.5-flash-lite",
    "openai/gpt-5-nano",
    "openai/gpt-4.1-nano",
    "meta-llama/llama-3.3-70b-instruct",
)


def _stage_one(settings: Settings, args: argparse.Namespace):
    """Run a real crawl and return (strict survivors, recall survivors, raw).

    The estimate is only worth anything if it is measured on the jobs that
    would really be sent, so this does the whole fetch — it just never calls
    the model.
    """
    from . import pipeline
    from .sources import build_client, build_sources

    client = build_client(settings)
    try:
        with JobRepository(settings.db_path) as repo:
            sources = build_sources(settings, client, repo.active_ats_boards())
        print(f"Fetching {len(sources)} sources...")
        raw, stats = pipeline.fetch_all(sources, settings.max_workers)
    finally:
        client.close()

    strict = pipeline.match(raw, settings, recall=False)
    recall = pipeline.match(raw, settings, recall=True)
    return strict, recall, raw, stats


def cmd_llm(settings: Settings, args: argparse.Namespace) -> int:
    from .llm.estimate import estimate_batches, format_estimate
    from .llm.prompts import PROMPT_VERSION, TASK
    from .sources import build_client

    actions = (args.estimate or args.compare or args.models
               or args.fit_report or args.cover_note)
    if args.status or not actions:
        print(f"Key         : {'set' if settings.llm.api_key else 'NOT SET'}")
        print(f"Model       : {settings.llm.model}")
        print(f"Batch size  : {settings.llm.batch_size} jobs/request")
        print(f"Confidence  : accept the LLM track at >= {settings.llm.min_confidence}")
        print(f"Daily cap   : ${settings.llm.daily_cap_usd:.2f}")
        print(f"Prompt ver. : v{PROMPT_VERSION} (task '{TASK}')")
        print(f"Status      : {'ON' if settings.llm.configured else 'OFF — ' + settings.llm.why_not()}")

        from .llm.cv import TRACK_SLUGS, load_cv_set
        cvs = load_cv_set(settings.llm.cv_dir, settings.llm.cv_path)
        print(f"CVs         : {cvs.describe()}")
        if not cvs.loaded:
            print("              (fit scoring and cover notes stay off without one)")
        else:
            for track in TRACK_SLUGS:
                cv = cvs.for_track(track)
                where = Path(cv.path).name if cv else "— none, not scored"
                print(f"  {track:<16} {where}")

        with JobRepository(settings.db_path) as repo:
            cached = repo.llm_cache_size(settings.llm.model, PROMPT_VERSION)
            spend = repo.llm_spend_summary(7)
            today = repo.llm_spend_today()
        print(f"\nCached      : {cached} job(s) for this model + prompt version")
        print(f"Spent today : ${today:.4f} of ${settings.llm.daily_cap_usd:.2f}")
        if spend:
            print(f"\n  {'day':<12} {'reqs':>5} {'jobs':>6} {'in tok':>9} "
                  f"{'out tok':>8} {'cost':>9} {'fails':>6}")
            for row in spend:
                print(f"  {row['day']:<12} {row['requests']:>5} {row['jobs'] or 0:>6} "
                      f"{row['prompt_tokens'] or 0:>9,} {row['completion_tokens'] or 0:>8,} "
                      f"${row['cost'] or 0:>8.4f} {row['failures']:>6}")
        if not actions:
            return 0

    if args.estimate or args.models:
        strict, recall, raw, _ = _stage_one(settings, args)
        print(f"\n── Stage one " + "─" * 48)
        print(f"  raw postings crawled          {len(raw):,}")
        print(f"  survive the strict filter     {len(strict):,}   (today's behaviour)")
        print(f"  survive the loosened filter   {len(recall):,}   (what the LLM would see)")
        print(f"  extra jobs the LLM must judge {len(recall) - len(strict):,}")

        with JobRepository(settings.db_path) as repo:
            keys = {job.fingerprint for job in recall}
            cached = sum(1 for fp in keys if repo.llm_cache_get(
                f"{fp}|{settings.llm.model}|v{PROMPT_VERSION}|{TASK}") is not None)

        http = build_client(settings)
        try:
            models = CHEAP_MODELS if args.models else (settings.llm.model,)
            for model in models:
                try:
                    estimate = estimate_batches(recall, model, settings.llm.batch_size, http)
                except Exception as exc:  # noqa: BLE001
                    print(f"\n  {model}: could not price — {exc}")
                    continue
                estimate.cached = cached
                print("\n" + format_estimate(estimate, f"── {model} " + "─" * max(4, 46 - len(model))))
        finally:
            http.close()

        print("\n  Token counts are estimated at 4 chars/token (no tokenizer is")
        print("  installed); treat them as +/-15%. Cost is priced against")
        print("  OpenRouter's live rate card, fetched just now.")
        print(f"\n  A daily run only pays for jobs it has not seen before, so the")
        print(f"  figure above is the one-off first run. {cached} of {len(recall)} are cached already.")

    if args.cover_note:
        return _cmd_cover_note(settings, args)
    if args.fit_report:
        return _cmd_fit_report(settings, args)
    if args.compare:
        return _cmd_llm_compare(settings, args)
    return 0


def _load_cv_or_explain(settings: Settings):
    from .llm.cv import load_cv_set

    cvs = load_cv_set(settings.llm.cv_dir, settings.llm.cv_path)
    if not cvs.loaded:
        print(f"\nNo CV — {cvs.error}.")
        print("Put one CV per track in cv/ (magento.md, php.md, ai.md,")
        print("devops.md), or point JOBHUNT_CV_PATH at a single .md/.txt file.")
    return cvs


def _cmd_fit_report(settings: Settings, args: argparse.Namespace) -> int:
    """Score a crawl for fit and show whether the scoring is calibrated."""
    from .llm import LlmEnricher

    if not settings.llm.configured:
        print(f"\nCannot fit-score — {settings.llm.why_not()}.")
        return 1
    cvs = _load_cv_or_explain(settings)
    if not cvs.loaded:
        return 1

    _, recall, _, _ = _stage_one(settings, args)
    sample = recall[:args.limit] if args.limit else recall
    print(f"\nFit-scoring {len(sample)} of {len(recall)} stage-one survivors "
          f"against {cvs.describe()}...")

    http = build_client(settings)
    try:
        with JobRepository(settings.db_path) as repo:
            status = LlmEnricher(settings.llm, repo, http).enrich(sample, cv=cvs)
    finally:
        http.close()

    print(f"\n{status.describe()}\n")
    scored = [job for job in sample if job.fit_score is not None]
    if not scored:
        print("Nothing was scored — see the errors above.")
        return 1

    # Per track, not pooled. A single histogram hides the thing this report
    # exists to catch: one CV being thinner than the others.
    _distribution("ALL TRACKS", scored)
    by_track = {}
    for job in scored:
        by_track.setdefault(job.track or "(none)", []).append(job)
    if len(by_track) > 1:
        for track, group in sorted(by_track.items()):
            _distribution(track, group)

    if status.fit_unscored:
        print(f"\n  {status.fit_unscored} job(s) were not scored at all:")
        for track, reason in sorted(status.fit_missing.items()):
            print(f"    {track:<16} {reason}")

    print("\n── Top 10 by fit " + "─" * 44)
    for job in sorted(scored, key=lambda j: -j.fit_score)[:10]:
        print(f"\n  {job.fit_score:>3}  {job.title[:64]}")
        print(f"       {job.company[:34]} | {job.track} | rank {job.keyword_score}")
        print(f"       {job.fit_verdict}")
        if job.cv_gaps:
            print(f"       gaps: {', '.join(job.cv_gaps)}")
    print(f"\n  Cost of this report: ${status.cost:.4f}")
    return 0


def _distribution(label: str, scored: list) -> None:
    """One decile histogram. Deciles because the question is whether the
    scoring uses the range or piles everything into one band."""
    values = sorted(job.fit_score for job in scored)
    if not values:
        return
    print(f"\n── {label} " + "─" * max(4, 44 - len(label)))
    buckets = {}
    for value in values:
        buckets.setdefault(min(9, value // 10), []).append(value)
    widest = max(len(v) for v in buckets.values())
    for decile in range(9, -1, -1):
        group = buckets.get(decile, [])
        bar = "█" * int(34 * len(group) / widest) if group else ""
        share = 100 * len(group) / len(values)
        print(f"  {decile * 10:>3}-{decile * 10 + 9:<3} {len(group):>5} "
              f"{share:>5.1f}%  {bar}")
    mean = sum(values) / len(values)
    median = values[len(values) // 2]
    spread = values[int(len(values) * 0.9)] - values[int(len(values) * 0.1)]
    clustered = sum(1 for v in values if 65 <= v <= 75) * 100 / len(values)
    print(f"  n={len(values)}  min={values[0]}  median={median}  mean={mean:.1f}  "
          f"max={values[-1]}  p10-p90={spread}  |  {clustered:.0f}% in 65-75")


def _cmd_cover_note(settings: Settings, args: argparse.Namespace) -> int:
    """Draft a cover note for one job. Printed, never written to the sheet."""
    from .llm import LlmEnricher

    if not settings.llm.configured:
        print(f"Cannot draft — {settings.llm.why_not()}.")
        return 1
    cvs = _load_cv_or_explain(settings)
    if not cvs.loaded:
        return 1

    needle = args.cover_note.strip()
    with JobRepository(settings.db_path) as repo:
        matches = [
            job for job in repo.load_jobs()
            if job.fingerprint.startswith(needle) or needle.lower() in job.url.lower()
        ]
        if not matches:
            print(f"No job matches {needle!r}. The Fingerprint column of the "
                  f"sheet holds the id; a URL fragment works too.")
            return 1
        if len(matches) > 1:
            print(f"{needle!r} matches {len(matches)} jobs — be more specific:")
            for job in matches[:10]:
                print(f"  {job.fingerprint}  {job.title[:56]} @ {job.company[:24]}")
            return 1

        job = matches[0]
        http = build_client(settings)
        try:
            result = LlmEnricher(settings.llm, repo, http).cover_note(job, cvs)
        finally:
            http.close()

    if result.get("error"):
        print(f"Could not draft a cover note — {result['error']}")
        return 1

    print(f"\n{job.title} @ {job.company}")
    print(f"{job.url}\n")
    print(result["cover_note"])
    if result.get("missing_number"):
        print("\n  NOTE: the CV had no usable number for sentence two — add one "
              "to the CV rather than inventing it here.")
    if result.get("missing_company_hook"):
        print("\n  NOTE: the posting said nothing specific enough to praise "
              "honestly, so sentence three is thin. Read the posting yourself.")
    if result.get("cached"):
        print("\n  (from cache — same job, same CV, same answer, no charge)")
    return 0


def _cmd_llm_compare(settings: Settings, args: argparse.Namespace) -> int:
    """Classify a sample and print keyword track vs LLM track side by side."""
    from .llm import LlmEnricher

    if not settings.llm.configured:
        print(f"\nCannot compare — {settings.llm.why_not()}.")
        print("Set OPENROUTER_API_KEY in .env, then re-run.")
        return 1

    _, recall, _, _ = _stage_one(settings, args)
    sample = recall[:args.compare]
    print(f"\nClassifying {len(sample)} of {len(recall)} stage-one survivors...")

    http = build_client(settings)
    try:
        with JobRepository(settings.db_path) as repo:
            status = LlmEnricher(settings.llm, repo, http).enrich(sample)
    finally:
        http.close()

    print(f"\n{status.describe()}\n")
    print(f"  {'#':>3} {'keyword track':<16} {'LLM track':<16} {'conf':>5}  "
          f"{'real location':<22} role")
    disagree = 0
    for index, job in enumerate(sample, start=1):
        keyword = job.keyword_track or "(none)"
        llm = job.llm_track or "(no answer)"
        flag = " "
        if job.llm_track and job.llm_track != (job.keyword_track or "None"):
            disagree += 1
            flag = "*"
        print(f"{flag} {index:>3} {keyword:<16} {llm:<16} {job.llm_confidence:>5.2f}  "
              f"{(job.real_location or '-')[:22]:<22} {job.title[:44]}")

    print(f"\n  {disagree} of {len(sample)} disagree (marked *).")
    print(f"  Cost of this sample: ${status.cost:.4f}")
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
        statuses = sync.check()
        failed = [s for s in statuses if s.enabled and not s.ok]
        enabled = [s for s in statuses if s.enabled and s.ok]
        if failed:
            print(f"  access  FAILED — {failed[0].error}")
            print(f"  share the sheet with {sync.service_account_email()} as Editor")
            failures += 1
        elif enabled:
            tabs = ", ".join(s.sheet_name for s in enabled)
            print(f"  access  OK — '{enabled[0].spreadsheet_title}' / tabs: {tabs}")
        else:
            reason = statuses[0].skipped_reason if statuses else "unknown"
            print(f"  not configured — {reason}")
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
    "sources": cmd_sources,
    "providers": cmd_providers,
    "ats": cmd_ats,
    "llm": cmd_llm,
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
