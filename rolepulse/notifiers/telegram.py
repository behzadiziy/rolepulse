"""Telegram delivery — a daily status report for the admin.

Sends a message, not a file: whether the sheet was updated, how many new jobs
were found, and a short highlight list. The full detail lives in the Google
Sheet, which the message links to.

Credentials come from .env (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS) and are
never logged. Delivery is attempted per chat id independently so one bad id
does not stop the others.
"""

import html
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

from ..config import TelegramSettings
from ..domain.scoring import effective_score
from ..exporters.google_sheets import describe_multi
from ..status import RunStatus

API_BASE = "https://api.telegram.org/bot{token}/{method}"
MESSAGE_LIMIT = 4096
CAPTION_LIMIT = 1024
SEND_TIMEOUT = 60


@dataclass
class DeliveryResult:
    chat_id: str
    ok: bool
    detail: str = ""


@dataclass
class NotificationReport:
    results: list[DeliveryResult] = field(default_factory=list)
    skipped_reason: str = ""

    @property
    def sent(self) -> int:
        return sum(1 for r in self.results if r.ok)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if not r.ok)

    @property
    def ok(self) -> bool:
        return bool(self.results) and self.failed == 0


class TelegramNotifier:
    def __init__(self, settings: TelegramSettings):
        self.settings = settings

    # ── public API ───────────────────────────────────────────────────────────

    def send_status(self, status: RunStatus) -> NotificationReport:
        """Send the daily status report to every configured chat."""
        if not self.settings.configured:
            return NotificationReport(skipped_reason=_missing_config())
        return self._broadcast(self.compose(status))

    def send_test(self) -> NotificationReport:
        if not self.settings.configured:
            return NotificationReport(skipped_reason=_missing_config())
        return self._broadcast(
            "<b>rolepulse</b>\nTest message — the bot is wired up correctly."
        )

    def send_document(self, caption: str, path: Path) -> NotificationReport:
        """Attach a file. No longer used by the daily run; kept for manual
        exports via `notify --send-csv`."""
        if not self.settings.configured:
            return NotificationReport(skipped_reason=_missing_config())

        report = NotificationReport()
        for chat_id in self.settings.chat_ids:
            try:
                with path.open("rb") as handle:
                    self._call(
                        "sendDocument",
                        data={"chat_id": chat_id, "caption": caption[:CAPTION_LIMIT],
                              "parse_mode": "HTML"},
                        files={"document": (path.name, handle, "text/csv")},
                    )
                report.results.append(DeliveryResult(chat_id, True, path.name))
            except Exception as exc:  # noqa: BLE001
                report.results.append(DeliveryResult(chat_id, False, _describe(exc)))
        return report

    def verify_bot(self) -> tuple[bool, str]:
        """getMe — confirms the token without messaging anyone."""
        if not self.settings.bot_token:
            return False, "TELEGRAM_BOT_TOKEN is not set"
        try:
            bot = self._call("getMe").get("result", {})
            return True, f"@{bot.get('username', '?')} ({bot.get('first_name', '')})"
        except Exception as exc:  # noqa: BLE001
            return False, _describe(exc)

    # ── message composition ──────────────────────────────────────────────────

    def compose(self, status: RunStatus) -> str:
        """Build the status report.

        Kept pure and separate from sending so the wording can be tested
        without touching the network.
        """
        lines = [self._headline(status), ""]
        lines += self._sheet_lines(status)

        if status.found_new:
            if status.by_track:
                lines.append("")
                lines.append(" · ".join(
                    f"{html.escape(track)} <b>{n}</b>"
                    for track, n in status.by_track.items()
                ))
            if status.highlights:
                lines.append("")
                lines += [self._job_line(job) for job in status.highlights]
                remaining = status.new_count - len(status.highlights)
                if remaining > 0:
                    lines.append(f"<i>+{remaining} more in the sheet.</i>")

        lines.append("")
        lines.append(self._footer(status))

        if status.source_failed:
            failed = ", ".join(html.escape(s) for s in status.source_failed[:4])
            lines.append(f"⚠️ Sources down: {failed}")

        text = "\n".join(lines)
        return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 24] + "\n<i>…</i>"

    @staticmethod
    def _headline(status: RunStatus) -> str:
        sheets = status.sheets
        if sheets and any(s.enabled and not s.ok for s in sheets):
            return f"🔴 <b>rolepulse — sheet update FAILED</b>"
        if not status.found_new:
            return "⚪️ <b>rolepulse — no new jobs today</b>"
        plural = "s" if status.new_count != 1 else ""
        return f"🟢 <b>rolepulse — {status.new_count} new job{plural}</b>"

    @staticmethod
    def _sheet_lines(status: RunStatus) -> list[str]:
        sheets = status.sheets
        if not sheets or not any(s.enabled for s in sheets):
            reason = sheets[0].skipped_reason if sheets else "not configured"
            return [f"📄 Sheet: <i>not configured</i> — {html.escape(reason)}"]

        enabled = [s for s in sheets if s.enabled]
        failed = [s for s in enabled if not s.ok]
        if failed:
            return [f"📄 Sheet: <b>FAILED</b>\n<code>{html.escape(failed[0].error)}</code>"]

        total = sum(s.appended for s in enabled)
        if total == 0:
            line = "📄 Sheet: unchanged — nothing new to add"
        else:
            line = f"📄 Sheet: <b>updated</b> — {describe_multi(sheets)}"

        url = next((s.url for s in enabled if s.url), "")
        if url:
            line += f'\n<a href="{html.escape(url, quote=True)}">Open the sheet →</a>'
        return [line]

    @staticmethod
    def _job_line(job) -> str:
        title = html.escape(job.title[:58])
        company = html.escape(job.company[:26])
        return (f'• <a href="{html.escape(job.url, quote=True)}">{title}</a>\n'
                f"   {company} · <i>{round(effective_score(job))} · {job.age_label}</i>")

    @staticmethod
    def _footer(status: RunStatus) -> str:
        parts = [
            f"Scanned {status.raw_count} postings",
            f"{status.matched_count} matched",
            f"{status.duplicate_count} already known",
        ]
        if status.duration_seconds:
            parts.append(f"{status.duration_seconds:.0f}s")
        return "<i>" + " · ".join(parts) + "</i>"

    # ── transport ────────────────────────────────────────────────────────────

    def _broadcast(self, text: str) -> NotificationReport:
        report = NotificationReport()
        for chat_id in self.settings.chat_ids:
            try:
                self._call("sendMessage", data={
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                })
                report.results.append(DeliveryResult(chat_id, True, "status report sent"))
            except Exception as exc:  # noqa: BLE001
                report.results.append(DeliveryResult(chat_id, False, _describe(exc)))
        return report

    def _call(self, method: str, data: dict | None = None, files: dict | None = None) -> dict:
        """POST to the Bot API, honouring 429 retry_after once."""
        url = API_BASE.format(token=self.settings.bot_token, method=method)
        for attempt in range(2):
            response = requests.post(url, data=data, files=files, timeout=SEND_TIMEOUT)
            if response.status_code == 429 and attempt == 0:
                retry_after = _safe_json(response).get("parameters", {}).get("retry_after", 3)
                time.sleep(min(int(retry_after), 30))
                continue
            payload = _safe_json(response)
            if not response.ok or not payload.get("ok"):
                raise TelegramError(payload.get("description") or f"HTTP {response.status_code}")
            return payload
        raise TelegramError("rate limited by Telegram after retry")


class TelegramError(RuntimeError):
    pass


def _missing_config() -> str:
    return "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_IDS not set in .env"


def _safe_json(response) -> dict:
    try:
        return response.json()
    except ValueError:
        return {}


def _describe(exc: Exception) -> str:
    if isinstance(exc, TelegramError):
        return str(exc)
    return f"{type(exc).__name__}: {str(exc)[:120]}"
