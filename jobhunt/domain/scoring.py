"""Scoring, ranking and fingerprinting. Pure functions, no I/O.

A job is scored against every track and keeps its best result; that winning
track becomes the job's label. Ranking then decays the score by age, because
a perfect match posted five weeks ago is worth less than a good match posted
this morning.
"""

import hashlib
import re

from ..models import Job
from .tracks import NEGATIVE_TITLE, TRACK_ORDER, TRACKS, UNIVERSAL_BONUS

# (max age in days, multiplier) — first bucket that matches wins.
_DECAY = ((1, 1.0), (3, 0.92), (7, 0.80), (14, 0.65), (30, 0.45))
_DECAY_FLOOR = 0.30

_PARENTHETICAL_RE = re.compile(r"[\(\[\{].*?[\)\]\}]")
_TRAILING_CLAUSE_RE = re.compile(r"[-–—,|].*$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def has_negative_title(job: Job) -> bool:
    title = job.title.lower()
    return any(term in title for term in NEGATIVE_TITLE)


def _universal_bonus(job: Job) -> tuple[int, list[str]]:
    title, haystack = job.title.lower(), job.haystack
    bonus, hits = 0, []
    for keyword, weight in UNIVERSAL_BONUS.items():
        if keyword in haystack:
            bonus += weight * 2 if keyword in title else weight
            hits.append(keyword)
    return bonus, hits


def score(job: Job) -> tuple[str | None, int, list[str]]:
    """Return (track, score, matched keywords). Track is None when nothing fits."""
    if has_negative_title(job):
        return None, 0, []

    haystack, title = job.haystack, job.title.lower()
    bonus, bonus_hits = _universal_bonus(job)

    best_track, best_score, best_hits = None, -999, []
    for name, config in TRACKS.items():
        core = config.get("core", [])
        if core:
            # Tracks flagged core_in_title require the core term in the title.
            # Matching those against the body admitted anything whose
            # description mentioned AI or Kubernetes in passing, which is
            # nearly every tech posting.
            target = title if config.get("core_in_title") else haystack
            if not any(term in target for term in core):
                continue  # peripheral words alone cannot put a job in this track

        raw, hits = 0, []
        for keyword, weight in config["keywords"].items():
            if keyword in haystack:
                raw += weight * 2 if keyword in title else weight
                hits.append(keyword)
        if raw == 0:
            continue

        total = (raw + bonus) * config["priority"]
        if total > best_score:
            best_track, best_score, best_hits = name, total, hits

    if best_track is None:
        return None, 0, []
    return best_track, round(best_score), best_hits + bonus_hits[:4]


def decay(age_days: int) -> float:
    for threshold, multiplier in _DECAY:
        if age_days <= threshold:
            return multiplier
    return _DECAY_FLOOR


def effective_score(job: Job) -> float:
    """Match quality decayed by age. This is what results are ranked on."""
    return job.score * decay(job.age_days)


def fingerprint(job: Job) -> str:
    """Stable identity for a posting: company + normalised title.

    Parentheticals and trailing clauses are stripped so that
    "Senior PHP Developer (m/w/d)" and "Senior PHP Developer — Remote"
    collapse to the same job when the same company posts to several boards.
    """
    title = _PARENTHETICAL_RE.sub(" ", job.title.lower())
    title = _TRAILING_CLAUSE_RE.sub("", title)
    basis = _NON_ALNUM_RE.sub("", f"{job.company.lower()}{title}")
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


def enrich(job: Job) -> Job:
    """Attach track, score, hits and fingerprint in place."""
    job.track, job.score, job.hits = score(job)
    job.fingerprint = fingerprint(job)
    return job


def sort_jobs(jobs: list[Job], mode: str = "smart") -> list[Job]:
    """Always grouped by track priority first, then by the chosen mode."""
    def track_rank(job: Job) -> int:
        return TRACK_ORDER.index(job.track) if job.track in TRACK_ORDER else len(TRACK_ORDER)

    if mode == "date":
        key = lambda j: (track_rank(j), j.age_days, -j.score)
    elif mode == "score":
        key = lambda j: (track_rank(j), -j.score)
    else:  # smart
        key = lambda j: (track_rank(j), -effective_score(j))
    return sorted(jobs, key=key)


def dedupe(jobs: list[Job]) -> tuple[list[Job], int]:
    """Collapse jobs sharing a fingerprint within a single batch.

    Cross-run deduplication is the database's job; this only handles the same
    posting arriving from two boards in the same run.
    """
    seen, out = set(), []
    for job in jobs:
        if job.fingerprint in seen:
            continue
        seen.add(job.fingerprint)
        out.append(job)
    return out, len(jobs) - len(out)
