"""Runtime settings, assembled from defaults <- .env <- CLI flags.

Secrets live only in .env (gitignored). Everything else has a working default
so the crawler runs with no configuration at all.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"

DATA_DIR = PROJECT_ROOT / "data"
OUTPUT_DIR = PROJECT_ROOT / "output"
LOG_DIR = PROJECT_ROOT / "logs"


def load_env(path: Path = ENV_FILE) -> None:
    """Minimal .env loader — avoids a python-dotenv dependency.

    Existing environment variables always win, so systemd or the shell can
    override the file without editing it.
    """
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "") or ""
    return [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]


@dataclass
class TelegramSettings:
    bot_token: str = ""
    chat_ids: list[str] = field(default_factory=list)
    enabled: bool = False
    # Telegram rejects messages over 4096 chars; we summarise well below that.
    max_summary_jobs: int = 12

    @property
    def configured(self) -> bool:
        return bool(self.bot_token and self.chat_ids)


@dataclass
class Settings:
    # Fetching
    timeout: int = 25
    max_workers: int = 8
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    )

    # ATS boards to poll. Token = the slug in the careers URL.
    greenhouse_companies: list[str] = field(default_factory=lambda: ["gitlab"])
    lever_companies: list[str] = field(default_factory=lambda: ["smart-working-solutions"])
    ashby_companies: list[str] = field(default_factory=list)
    workable_companies: list[str] = field(default_factory=list)

    # Filtering / ranking
    region: str = "us"
    min_score: int = 0
    per_track: int = 25
    max_age_days: int = 0  # 0 = no limit
    sort_mode: str = "smart"
    required_locations: list[str] = field(default_factory=list)

    # Paths
    db_path: Path = DATA_DIR / "jobs.db"
    output_dir: Path = OUTPUT_DIR
    log_dir: Path = LOG_DIR

    telegram: TelegramSettings = field(default_factory=TelegramSettings)
    sheets: "SheetsSettings" = field(default_factory=lambda: _sheets_settings())

    @classmethod
    def load(cls) -> "Settings":
        load_env()
        settings = cls()

        settings.region = os.environ.get("JOBHUNT_REGION", settings.region)
        settings.per_track = _env_int("JOBHUNT_PER_TRACK", settings.per_track)
        settings.min_score = _env_int("JOBHUNT_MIN_SCORE", settings.min_score)
        settings.max_age_days = _env_int("JOBHUNT_MAX_AGE_DAYS", settings.max_age_days)
        settings.timeout = _env_int("JOBHUNT_TIMEOUT", settings.timeout)
        settings.max_workers = _env_int("JOBHUNT_MAX_WORKERS", settings.max_workers)

        if db := os.environ.get("JOBHUNT_DB_PATH"):
            settings.db_path = Path(db).expanduser()
        if out := os.environ.get("JOBHUNT_OUTPUT_DIR"):
            settings.output_dir = Path(out).expanduser()

        for key, attr in (
            ("JOBHUNT_GREENHOUSE", "greenhouse_companies"),
            ("JOBHUNT_LEVER", "lever_companies"),
            ("JOBHUNT_ASHBY", "ashby_companies"),
            ("JOBHUNT_WORKABLE", "workable_companies"),
        ):
            if os.environ.get(key):
                setattr(settings, attr, _env_list(key))

        settings.telegram = TelegramSettings(
            bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            chat_ids=_env_list("TELEGRAM_CHAT_IDS"),
        )
        settings.telegram.enabled = settings.telegram.configured

        settings.sheets = _sheets_settings()
        return settings

    def ensure_dirs(self) -> None:
        for path in (self.db_path.parent, self.output_dir, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)


def _sheets_settings() -> "SheetsSettings":
    """Built here rather than in SheetsSettings so config stays the single
    place that reads the environment."""
    from .exporters.google_sheets import SheetsSettings

    raw_path = os.environ.get("GOOGLE_CREDENTIALS_FILE", "").strip()
    credentials = None
    if raw_path:
        candidate = Path(raw_path).expanduser()
        # Relative paths resolve against the project, not the cwd, so the
        # systemd timer and an interactive shell agree on where the key is.
        credentials = candidate if candidate.is_absolute() else PROJECT_ROOT / candidate

    settings = SheetsSettings(
        credentials_file=credentials,
        spreadsheet_id=os.environ.get("GOOGLE_SPREADSHEET_ID", "").strip(),
        sheet_name=os.environ.get("GOOGLE_SHEET_NAME", "Jobs").strip() or "Jobs",
    )
    settings.enabled = settings.configured
    return settings
