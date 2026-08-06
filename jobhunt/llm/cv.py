"""Loading the CVs, once per run.

One CV per track, because a fit score is only meaningful when the document it
was scored against is the one that role would actually be judged on. A
Magento-shaped CV scored against a DevOps posting produces a number that
measures the CV's shape rather than the candidate's chances.

Each CV's hash becomes part of its fit cache key. That is not tidiness: edit a
CV and every cached score is about a document that no longer exists, so the
hash is what makes them recompute instead of quietly answering about last
month's version.

Resolution order:

    JOBHUNT_CV_PATH set   one CV, used for every track (explicit override)
    cv/ directory         one CV per track, by slug — the normal case
    cv.md in the root     one CV, used for every track (legacy)
    none of the above     fit scoring and cover notes stay off

A track with no CV of its own is NOT quietly given another track's. It goes
unscored and the run says so, because a plausible-looking 74 produced from
the wrong document is worse than a blank cell.
"""

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

READABLE_SUFFIXES = (".md", ".markdown", ".txt", ".text")
MAX_BYTES = 200_000

# Track name -> the filename stem its CV lives under. Slugs rather than track
# names because "PHP / Laravel" cannot be a filename.
TRACK_SLUGS = {
    "Magento 2": "magento",
    "PHP / Laravel": "php",
    "AI Automation": "ai",
    "DevOps": "devops",
}

# Optional catch-all for tracks with no dedicated CV.
DEFAULT_SLUG = "default"


@dataclass
class Cv:
    text: str = ""
    digest: str = ""
    path: str = ""
    slug: str = ""
    error: str = ""

    @property
    def loaded(self) -> bool:
        return bool(self.text)

    def describe(self) -> str:
        if self.loaded:
            return f"{self.path} ({len(self.text):,} chars, {self.digest})"
        return self.error or "not loaded"


@dataclass
class CvSet:
    """Every CV available this run, and which one a given job gets."""

    by_slug: dict = field(default_factory=dict)
    directory: str = ""
    error: str = ""
    # True when one CV covers every track (JOBHUNT_CV_PATH or legacy cv.md).
    single: bool = False

    @property
    def loaded(self) -> bool:
        return any(cv.loaded for cv in self.by_slug.values())

    @classmethod
    def of_single(cls, cv) -> "CvSet":
        """Wrap one CV so it answers for every track."""
        if cv is None:
            return cls(error="no CV configured")
        if not cv.loaded:
            return cls(error=cv.error)
        return cls(by_slug={DEFAULT_SLUG: cv}, single=True,
                   directory=str(Path(cv.path).parent))

    def for_track(self, track) -> "Cv | None":
        """The CV for this track, or None. Never another track's."""
        if self.single:
            return self.by_slug.get(DEFAULT_SLUG)
        slug = TRACK_SLUGS.get(track or "")
        if slug:
            cv = self.by_slug.get(slug)
            if cv is not None and cv.loaded:
                return cv
        fallback = self.by_slug.get(DEFAULT_SLUG)
        return fallback if fallback is not None and fallback.loaded else None

    def for_job(self, job) -> "Cv | None":
        return self.for_track(job.track)

    def missing_for(self, track) -> str:
        slug = TRACK_SLUGS.get(track or "", DEFAULT_SLUG)
        where = self.directory or "the CV directory"
        return f"no {slug}.md in {where}"

    def describe(self) -> str:
        if self.error and not self.loaded:
            return self.error
        if self.single:
            cv = self.by_slug[DEFAULT_SLUG]
            return f"one CV for every track — {cv.describe()}"
        have = [slug for slug, cv in sorted(self.by_slug.items()) if cv.loaded]
        missing = [slug for slug in sorted(set(TRACK_SLUGS.values()))
                   if slug not in have]
        text = f"{self.directory}: {', '.join(have) if have else 'none loaded'}"
        if missing:
            text += f" (no CV for {', '.join(missing)})"
        return text


def load_cv(path) -> Cv:
    """Read one CV. Never raises — a missing CV disables a feature, not a run."""
    if not path:
        return Cv(error="JOBHUNT_CV_PATH not set")

    candidate = Path(path).expanduser()
    if not candidate.exists():
        return Cv(path=str(candidate), error=f"no CV at {candidate}")
    if candidate.suffix.lower() not in READABLE_SUFFIXES:
        return Cv(path=str(candidate), error=(
            f"{candidate.suffix} is not readable as text — export the CV to "
            f".md or .txt and point JOBHUNT_CV_PATH at that"
        ))

    try:
        raw = candidate.read_bytes()[:MAX_BYTES]
        text = raw.decode("utf-8", errors="replace").strip()
    except OSError as exc:
        return Cv(path=str(candidate), error=f"could not read {candidate}: {exc}")

    if not text:
        return Cv(path=str(candidate), error=f"{candidate} is empty")

    return Cv(
        text=text,
        # Short is fine: this distinguishes versions of one file, it is not
        # guarding against anything adversarial.
        digest=hashlib.sha1(text.encode("utf-8")).hexdigest()[:12],
        path=str(candidate),
        slug=candidate.stem.lower(),
    )


def load_cv_set(cv_dir=None, cv_path=None) -> CvSet:
    """Resolve every CV for this run. Never raises."""
    if cv_path:
        # An explicit single path wins: it is someone deliberately saying
        # "use this one for everything".
        return CvSet.of_single(load_cv(cv_path))

    if not cv_dir:
        return CvSet(error="no CV configured (JOBHUNT_CV_DIR / JOBHUNT_CV_PATH)")

    directory = Path(cv_dir).expanduser()
    if not directory.is_dir():
        return CvSet(directory=str(directory),
                     error=f"no CV directory at {directory}")

    by_slug = {}
    for slug in sorted(set(TRACK_SLUGS.values()) | {DEFAULT_SLUG}):
        for suffix in READABLE_SUFFIXES:
            candidate = directory / f"{slug}{suffix}"
            if candidate.exists():
                cv = load_cv(candidate)
                cv.slug = slug
                by_slug[slug] = cv
                break

    if not by_slug:
        wanted = ", ".join(f"{s}.md" for s in sorted(set(TRACK_SLUGS.values())))
        return CvSet(directory=str(directory),
                     error=f"{directory} has none of: {wanted}")

    return CvSet(by_slug=by_slug, directory=str(directory))
