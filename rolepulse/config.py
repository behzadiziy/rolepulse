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


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


# Every free API key the crawler knows how to use. Listed here so `doctor`
# and `sources` can report on them without importing any source module.
API_KEY_VARS = (
    "ADZUNA_APP_ID", "ADZUNA_APP_KEY", "ADZUNA_COUNTRY",
    "USAJOBS_EMAIL", "USAJOBS_API_KEY",
    "FINDWORK_API_KEY",
)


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
class LlmSettings:
    """The optional OpenRouter layer. Absent key = absent layer."""

    api_key: str = ""
    # Cheap, fast, 1M context, reliable JSON. Override with OPENROUTER_MODEL.
    model: str = "google/gemini-2.5-flash-lite"
    batch_size: int = 10
    # Below this the model's verdict is noted but the keyword track is kept.
    min_confidence: float = 0.5
    daily_cap_usd: float = 1.00
    timeout: int = 120
    enabled: bool = True
    # Fit scoring needs a CV. No CV = no fit scoring, and the rest of the
    # layer carries on: it is one task of three, not a prerequisite.
    #
    # cv_dir holds one CV per track (php.md, ai.md, devops.md).
    # cv_path is the override that uses a single CV for every track.
    cv_dir: "Path | None" = None
    cv_path: "Path | None" = None

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.api_key and self.model)

    def why_not(self) -> str:
        if not self.enabled:
            return "disabled by ROLEPULSE_LLM=0"
        if not self.api_key:
            return "OPENROUTER_API_KEY not set"
        if not self.model:
            return "OPENROUTER_MODEL is empty"
        return ""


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
    smartrecruiters_companies: list[str] = field(default_factory=list)
    recruitee_companies: list[str] = field(default_factory=list)
    personio_companies: list[str] = field(default_factory=list)

    # Third-party providers. Off unless providers.yaml says otherwise.
    providers_file: "Path | None" = None
    only_providers: list = field(default_factory=list)
    free_only: bool = False

    # Boards the harvester found for itself, polled alongside the above.
    ats_discovery: bool = True
    # A discovered board that has produced no scored match in this many days
    # stops being polled. The record is kept so it isn't found again tomorrow.
    ats_retire_after_days: int = 30

    # Per-source switches, by the slug in sources.BOARDS. An allowlist wins
    # over the denylist when both are set.
    enabled_sources: set = field(default_factory=set)
    disabled_sources: set = field(default_factory=set)

    # Free API keys, by env var name. Read here so no source touches os.environ
    # and a missing key is a skip rather than a failure.
    api_keys: dict = field(default_factory=dict)

    # Filtering / ranking
    region: str = "us"
    min_score: int = 0
    per_track: int = 25
    max_age_days: int = 0  # 0 = no limit
    remote_only: set = field(default_factory=set)  # empty = no filter
    strict_filters: bool = True
    sort_mode: str = "smart"
    required_locations: list[str] = field(default_factory=list)

    # RemoteYeah crawler options
    remoteyeah_roles: list[str] = field(
        default_factory=lambda: ["PHP", "Laravel", "DevOps Engineer", "Machine Learning"]
    )
    remoteyeah_max_pages: int = 3
    remoteyeah_delay: float = 1.0

    # Paths
    db_path: Path = DATA_DIR / "jobs.db"
    output_dir: Path = OUTPUT_DIR
    log_dir: Path = LOG_DIR

    telegram: TelegramSettings = field(default_factory=TelegramSettings)
    sheets: "SheetsSettings" = field(default_factory=lambda: _sheets_settings())
    llm: LlmSettings = field(default_factory=LlmSettings)

    @classmethod
    def load(cls) -> "Settings":
        load_env()
        settings = cls()

        settings.region = os.environ.get("ROLEPULSE_REGION", settings.region)
        settings.per_track = _env_int("ROLEPULSE_PER_TRACK", settings.per_track)
        settings.min_score = _env_int("ROLEPULSE_MIN_SCORE", settings.min_score)
        settings.max_age_days = _env_int("ROLEPULSE_MAX_AGE_DAYS", settings.max_age_days)
        settings.remote_only = {v.lower() for v in _env_list("ROLEPULSE_REMOTE_ONLY")}
        settings.strict_filters = _env_flag("ROLEPULSE_STRICT_FILTERS", settings.strict_filters)
        settings.timeout = _env_int("ROLEPULSE_TIMEOUT", settings.timeout)
        settings.max_workers = _env_int("ROLEPULSE_MAX_WORKERS", settings.max_workers)

        roles = _env_list("ROLEPULSE_REMOTEYEAH_ROLES") or _env_list("TARGET_ROLES")
        if roles:
            settings.remoteyeah_roles = roles
        settings.remoteyeah_max_pages = _env_int(
            "ROLEPULSE_REMOTEYEAH_MAX_PAGES", settings.remoteyeah_max_pages
        )
        settings.remoteyeah_delay = _env_float(
            "ROLEPULSE_REMOTEYEAH_DELAY", settings.remoteyeah_delay
        )

        if db := os.environ.get("ROLEPULSE_DB_PATH"):
            settings.db_path = Path(db).expanduser()
        if out := os.environ.get("ROLEPULSE_OUTPUT_DIR"):
            settings.output_dir = Path(out).expanduser()

        for key, attr in (
            ("ROLEPULSE_GREENHOUSE", "greenhouse_companies"),
            ("ROLEPULSE_LEVER", "lever_companies"),
            ("ROLEPULSE_ASHBY", "ashby_companies"),
            ("ROLEPULSE_WORKABLE", "workable_companies"),
            ("ROLEPULSE_SMARTRECRUITERS", "smartrecruiters_companies"),
            ("ROLEPULSE_RECRUITEE", "recruitee_companies"),
            ("ROLEPULSE_PERSONIO", "personio_companies"),
        ):
            if os.environ.get(key):
                setattr(settings, attr, _env_list(key))

        settings.enabled_sources = set(_env_list("ROLEPULSE_SOURCES"))
        settings.disabled_sources = set(_env_list("ROLEPULSE_DISABLE_SOURCES"))
        settings.ats_discovery = _env_flag("ROLEPULSE_ATS_DISCOVERY", settings.ats_discovery)
        settings.ats_retire_after_days = _env_int(
            "ROLEPULSE_ATS_RETIRE_DAYS", settings.ats_retire_after_days
        )
        settings.api_keys = {name: os.environ.get(name, "").strip() for name in API_KEY_VARS}

        settings.telegram = TelegramSettings(
            bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            chat_ids=_env_list("TELEGRAM_CHAT_IDS"),
        )
        settings.telegram.enabled = settings.telegram.configured

        settings.sheets = _sheets_settings(settings.output_dir)
        settings.llm = _llm_settings()

        raw = os.environ.get("ROLEPULSE_PROVIDERS_FILE", "").strip()
        candidate = Path(raw).expanduser() if raw else PROJECT_ROOT / "providers.yaml"
        settings.providers_file = (candidate if candidate.is_absolute()
                                   else PROJECT_ROOT / candidate)
        return settings

    def ensure_dirs(self) -> None:
        for path in (self.db_path.parent, self.output_dir, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _llm_settings() -> LlmSettings:
    defaults = LlmSettings()
    return LlmSettings(
        api_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
        model=os.environ.get("OPENROUTER_MODEL", "").strip() or defaults.model,
        batch_size=_env_int("ROLEPULSE_LLM_BATCH_SIZE", defaults.batch_size),
        min_confidence=_env_float("ROLEPULSE_LLM_MIN_CONFIDENCE", defaults.min_confidence),
        daily_cap_usd=_env_float("ROLEPULSE_LLM_DAILY_CAP_USD", defaults.daily_cap_usd),
        timeout=_env_int("ROLEPULSE_LLM_TIMEOUT", defaults.timeout),
        enabled=_env_flag("ROLEPULSE_LLM", defaults.enabled),
        cv_dir=_cv_dir(),
        cv_path=_cv_path(),
    )


def _cv_dir() -> "Path | None":
    """Where the per-track CVs live. cv/ in the project root by default."""
    raw = os.environ.get("ROLEPULSE_CV_DIR", "").strip()
    if not raw:
        default = PROJECT_ROOT / "cv"
        return default if default.is_dir() else None
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else PROJECT_ROOT / candidate


def _cv_path() -> "Path | None":
    """An explicit single CV, used for every track. Overrides cv_dir.

    Only honoured when set deliberately; the legacy cv.md in the project root
    is still picked up so an older install keeps working.
    """
    raw = os.environ.get("ROLEPULSE_CV_PATH", "").strip()
    if not raw:
        legacy = PROJECT_ROOT / "cv.md"
        return legacy if legacy.exists() else None
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else PROJECT_ROOT / candidate


def _sheets_settings(output_dir: Path = OUTPUT_DIR) -> "SheetsSettings":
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
        backup_dir=output_dir,
    )
    settings.enabled = settings.configured
    return settings
