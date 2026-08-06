"""Stage two: batch, cache, call, parse, and fall back when any of it fails.

Three tasks share this machinery — classification with extraction, CV fit
scoring, and cover notes. They differ only in what they send and what they do
with the answer, so batching, caching, retry, fallback and the spend cap are
written once here.

The rules this module exists to keep:

* A job is never dropped because the model misbehaved. Every failure path
  ends with the job keeping its keyword score and being reported anyway.
* The same job never costs twice. Results are cached under
  fingerprint + model + prompt_version + task, so a re-run is free and —
  because the cache is also what makes answers stable — always says the same
  thing. Fit results carry the CV's hash too: edit the CV and they recompute.
* Spending stops at the cap. The rest of the crawl finishes on keywords.
"""

import json
import logging
import re
from dataclasses import dataclass, field

from .client import LlmError, OpenRouterClient
from .cv import CvSet
from .prompts import (
    NONE_TRACK, NOT_STATED, PROMPT_VERSION, REMOTE_POLICIES, RESULT_FIELDS,
    RETRY_NUDGE, SENIORITIES, TASK, TASK_COVER, TASK_FIT, TRACKS,
    build_cover_messages, build_fit_messages, build_messages, prompt_version,
)

log = logging.getLogger(__name__)

# Models sometimes wrap JSON in a fence despite being told not to.
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.I)

MAX_GAPS = 4
MAX_VERDICT_CHARS = 160
MAX_GAP_CHARS = 60


@dataclass
class LlmRunStatus:
    """What stage two did, reported to the console and the status line."""

    enabled: bool = False
    skipped_reason: str = ""
    model: str = ""
    considered: int = 0
    cached: int = 0
    enriched: int = 0
    fallback: int = 0
    requests: int = 0
    retries: int = 0
    parse_failures: int = 0
    budget_stopped: bool = False
    cost: float = 0.0
    spend_today: float = 0.0
    daily_cap: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    errors: list = field(default_factory=list)
    # Fit scoring runs as a second pass and reports its own tally.
    fit_scored: int = 0
    fit_cached: int = 0
    fit_skipped_reason: str = ""
    # Jobs on a track with no CV of its own. Counted rather than quietly
    # scored against somebody else's CV.
    fit_unscored: int = 0
    fit_missing: dict = field(default_factory=dict)

    def describe(self) -> str:
        if not self.enabled:
            return f"off ({self.skipped_reason})" if self.skipped_reason else "off"
        parts = [f"{self.enriched}/{self.considered} classified"]
        if self.cached:
            parts.append(f"{self.cached} from cache")
        if self.fit_scored:
            parts.append(f"{self.fit_scored} fit-scored"
                         + (f" ({self.fit_cached} cached)" if self.fit_cached else ""))
        elif self.fit_skipped_reason:
            parts.append(f"no fit scoring ({self.fit_skipped_reason})")
        if self.fit_unscored:
            tracks = ", ".join(sorted(self.fit_missing))
            parts.append(f"{self.fit_unscored} unscored — no CV for {tracks}")
        if self.requests:
            parts.append(f"{self.requests} request{'s' if self.requests != 1 else ''}")
        if self.fallback:
            parts.append(f"{self.fallback} fell back to keywords")
        if self.budget_stopped:
            parts.append(f"STOPPED at the ${self.daily_cap:.2f} daily cap")
        parts.append(f"${self.cost:.4f} this run, ${self.spend_today:.4f} today")
        return ", ".join(parts)


class LlmEnricher:
    def __init__(self, settings, repo, http):
        self.settings = settings
        self.repo = repo
        self.http = http
        self._client = None

    # ── public API ───────────────────────────────────────────────────────────

    def enrich(self, jobs: list, cv=None) -> LlmRunStatus:
        """Classify, extract, and — when a CV is loaded — score fit. In place."""
        status = LlmRunStatus(
            model=self.settings.model,
            daily_cap=self.settings.daily_cap_usd,
        )

        # Whatever happens next, the keyword answer stays on the job so the
        # two can be compared and so nothing is lost if the model is not used.
        for job in jobs:
            job.keyword_track = job.track
            job.keyword_score = job.score

        if not self.settings.configured:
            status.skipped_reason = self.settings.why_not()
            return status

        status.enabled = True
        status.considered = len(jobs)
        status.spend_today = self.repo.llm_spend_today()

        self._run(jobs, status, TASK, "", build_messages, _clean_row, self._apply)

        # Fit scoring runs after classification on purpose: by now a job's
        # track may have been corrected by the model, so the CV it is scored
        # against reflects what the role actually is rather than what the
        # keywords guessed.
        self._fit(jobs, status, cv)

        if status.budget_stopped:
            log.warning("LLM daily cap of $%.2f reached — the rest of this run "
                        "scored on keywords.", self.settings.daily_cap_usd)
        return status

    def _fit(self, jobs, status, cv) -> None:
        """Score fit, one CV per track.

        Jobs are grouped by the CV that answers for their track, so a request
        carries one CV and the postings it is actually relevant to. That costs
        at most a few extra requests — the CV is sent once per batch, and
        mixing tracks into one batch would mean sending the wrong one.
        """
        cvs = cv if isinstance(cv, CvSet) else CvSet.of_single(cv)
        if not cvs.loaded:
            status.fit_skipped_reason = cvs.error or "no CV configured"
            return

        groups = {}
        for job in jobs:
            resolved = cvs.for_job(job)
            if resolved is None:
                track = job.track or "(none)"
                status.fit_unscored += 1
                status.fit_missing[track] = cvs.missing_for(job.track)
                continue
            groups.setdefault(resolved.digest, (resolved, []))[1].append(job)

        for digest, (resolved, group) in sorted(groups.items()):
            self._run(
                group, status, TASK_FIT, digest,
                # Bound at definition time: the loop variable would otherwise
                # be whatever it happened to be when the lambda finally ran.
                lambda batch, text=resolved.text: build_fit_messages(batch, text),
                _clean_fit_row, self._apply_fit,
                cached_counter="fit_cached", scored_counter="fit_scored",
            )

        for track, reason in sorted(status.fit_missing.items()):
            log.info("  no fit score for %s jobs — %s", track, reason)

    def cover_note(self, job, cv) -> dict:
        """Draft one cover note. Cached like everything else, so asking twice
        for the same job costs once and answers the same."""
        if not self.settings.configured:
            return {"error": self.settings.why_not()}

        cvs = cv if isinstance(cv, CvSet) else CvSet.of_single(cv)
        resolved = cvs.for_job(job)
        if resolved is None:
            return {"error": cvs.error or cvs.missing_for(job.track)}

        key = self._key(job, TASK_COVER, resolved.digest)
        cached = self.repo.llm_cache_get(key)
        if cached is not None:
            cached["cached"] = True
            return cached

        if self.repo.llm_spend_today() >= self.settings.daily_cap_usd:
            return {"error": f"daily cap of ${self.settings.daily_cap_usd:.2f} reached"}

        messages = build_cover_messages(job, resolved.text)
        for attempt in (1, 2):
            try:
                text, usage = self.client.chat(messages)
            except LlmError as exc:
                self.repo.record_llm_call(
                    model=self.settings.model, task=TASK_COVER, batch_size=1,
                    prompt_tokens=0, completion_tokens=0, cost=0.0,
                    ok=False, error=str(exc)[:300])
                return {"error": str(exc)}

            self.repo.record_llm_call(
                model=self.settings.model, task=TASK_COVER, batch_size=1,
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                cost=usage["cost"], ok=True, error=None)

            payload = _load_json(text)
            note = (payload or {}).get("cover_note") if isinstance(payload, dict) else None
            if note:
                result = {
                    "cover_note": str(note).strip(),
                    "missing_number": bool(payload.get("missing_number")),
                    "missing_company_hook": bool(payload.get("missing_company_hook")),
                    "cost": usage["cost"],
                }
                self.repo.llm_cache_put(key, job.fingerprint, self.settings.model,
                                        prompt_version(TASK_COVER), TASK_COVER, result)
                return result

            if attempt == 1:
                messages = messages + [
                    {"role": "assistant", "content": text[:2000]},
                    {"role": "user", "content": RETRY_NUDGE},
                ]

        return {"error": "the model did not return a usable cover note"}

    # ── the shared batch loop ────────────────────────────────────────────────

    def _run(self, jobs, status, task, extra, build, cleaner, apply,
             cached_counter="cached", scored_counter="enriched"):
        pending = []
        for job in jobs:
            cached = self.repo.llm_cache_get(self._key(job, task, extra))
            if cached is None:
                pending.append(job)
                continue
            apply(job, cached)
            setattr(status, cached_counter, getattr(status, cached_counter) + 1)
            setattr(status, scored_counter, getattr(status, scored_counter) + 1)

        for batch in _chunks(pending, self.settings.batch_size):
            if status.spend_today >= self.settings.daily_cap_usd:
                # Everything left keeps its keyword score; the run finishes.
                status.budget_stopped = True
                for job in batch:
                    self._fall_back(job, status, "daily cap reached", task)
                continue
            self._process(batch, status, task, extra, build, cleaner, apply,
                          scored_counter)

    def _process(self, batch, status, task, extra, build, cleaner, apply,
                 scored_counter):
        messages = build(batch)
        results = None
        text = ""

        for attempt in (1, 2):
            try:
                text, usage = self.client.chat(messages)
            except LlmError as exc:
                # A transport or credit failure is not a parse failure; there
                # is nothing to retry into, so the batch falls back.
                status.errors.append(str(exc))
                log.warning("LLM request failed (%s): %s", task, exc)
                self.repo.record_llm_call(
                    model=self.settings.model, task=task, batch_size=len(batch),
                    prompt_tokens=0, completion_tokens=0, cost=0.0,
                    ok=False, error=str(exc)[:300])
                for job in batch:
                    self._fall_back(job, status, str(exc), task)
                return

            status.requests += 1
            status.prompt_tokens += usage["prompt_tokens"]
            status.completion_tokens += usage["completion_tokens"]
            status.cost += usage["cost"]
            status.spend_today += usage["cost"]
            self.repo.record_llm_call(
                model=self.settings.model, task=task, batch_size=len(batch),
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                cost=usage["cost"], ok=True, error=None)

            results = _parse(text, len(batch), cleaner)
            if results is not None:
                break

            status.parse_failures += 1
            if attempt == 1:
                status.retries += 1
                log.warning("LLM reply (%s) would not parse; retrying once.", task)
                messages = messages + [
                    {"role": "assistant", "content": text[:2000]},
                    {"role": "user", "content": RETRY_NUDGE},
                ]

        if results is None:
            log.warning("LLM reply (%s) still unparseable after a retry — %d job(s) "
                        "scored on keywords instead.", task, len(batch))
            status.errors.append(f"unparseable {task} reply: {text[:120]!r}")
            for job in batch:
                self._fall_back(job, status, "unparseable reply", task)
            return

        for index, job in enumerate(batch, start=1):
            result = results.get(index)
            if result is None:
                # The reply parsed but skipped this posting. It still must not
                # vanish from the run.
                log.warning("LLM omitted posting %d (%s) from the %s reply — "
                            "keeping the keyword score.", index, job.title[:60], task)
                self._fall_back(job, status, "omitted from reply", task)
                continue
            self.repo.llm_cache_put(self._key(job, task, extra), job.fingerprint,
                                    self.settings.model, prompt_version(task),
                                    task, result)
            apply(job, result)
            setattr(status, scored_counter, getattr(status, scored_counter) + 1)

    # ── applying a result ────────────────────────────────────────────────────

    def _apply(self, job, result: dict) -> None:
        job.llm_track = result.get("track") or ""
        job.llm_confidence = float(result.get("confidence") or 0.0)
        job.real_location = result.get("real_location") or ""
        job.remote_policy = result.get("remote_policy") or ""
        job.salary = result.get("salary") or ""
        job.seniority = result.get("seniority") or ""
        job.visa = result.get("visa") or ""
        job.llm_status = "ok"

        # The model's verdict only replaces the keyword one when it is both a
        # real track and confident. "None" at high confidence is meaningful —
        # it is the model saying the keywords matched noise — but acting on it
        # is a separate decision from labelling, so the track is simply left
        # alone and the disagreement stays visible in the report.
        if (job.llm_track in TRACKS
                and job.llm_confidence >= self.settings.min_confidence):
            job.track = job.llm_track

    @staticmethod
    def _apply_fit(job, result: dict) -> None:
        job.fit_score = result.get("fit_score")
        job.fit_verdict = result.get("fit_verdict") or ""
        job.cv_gaps = list(result.get("cv_gaps") or [])

    def _fall_back(self, job, status: LlmRunStatus, reason: str, task: str) -> None:
        job.llm_status = f"fallback ({task}): {reason}"[:160]
        status.fallback += 1

    # ── plumbing ─────────────────────────────────────────────────────────────

    @property
    def client(self) -> OpenRouterClient:
        if self._client is None:
            self._client = OpenRouterClient(
                self.settings.api_key, self.settings.model, self.http,
                timeout=self.settings.timeout,
            )
        return self._client

    def _key(self, job, task: str = TASK, extra: str = "") -> str:
        return cache_key(job.fingerprint, self.settings.model,
                         prompt_version(task), task, extra)


def cache_key(fingerprint: str, model: str, version: int, task: str,
              extra: str = "") -> str:
    """Same job, same model, same question => same row, forever.

    `extra` carries anything else the answer depends on. For fit scoring that
    is the CV's hash, without which a re-run after editing the CV would serve
    scores about a document that no longer exists.
    """
    key = f"{fingerprint}|{model}|v{version}|{task}"
    return f"{key}|{extra}" if extra else key


def _chunks(items: list, size: int) -> list:
    size = max(1, size)
    return [items[i:i + size] for i in range(0, len(items), size)]


def _load_json(text: str):
    cleaned = _FENCE_RE.sub("", text or "").strip()
    if not cleaned:
        return None
    try:
        return json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return None


def _parse(text: str, expected: int, cleaner=None) -> "dict | None":
    """Turn a reply into {id: result}, or None when it cannot be trusted.

    Returning None is what triggers the retry, so this is deliberately strict
    about the envelope and forgiving about the contents: a missing salary is a
    "Not stated", but a reply that is not the agreed shape is a failure.
    """
    cleaner = cleaner or _clean_row
    payload = _load_json(text)
    if payload is None:
        return None

    rows = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or not rows:
        return None

    results = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            index = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        if not 1 <= index <= expected:
            continue
        results[index] = cleaner(row)

    return results or None


def _clean_row(row: dict) -> dict:
    """Coerce one classification result into the agreed vocabulary."""
    track = str(row.get("track") or "").strip()
    if track not in TRACKS:
        track = NONE_TRACK

    try:
        confidence = float(row.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(1.0, max(0.0, confidence))

    policy = str(row.get("remote_policy") or "").strip().title()
    if policy not in REMOTE_POLICIES:
        policy = "Unclear"

    seniority = str(row.get("seniority") or "").strip().title()
    if seniority not in SENIORITIES:
        seniority = NOT_STATED

    def text(name: str) -> str:
        value = str(row.get(name) or "").strip()
        return value[:200] if value else NOT_STATED

    return {
        "track": track,
        "confidence": round(confidence, 3),
        "real_location": text("real_location"),
        "remote_policy": policy,
        "salary": text("salary"),
        "seniority": seniority,
        "visa": text("visa"),
    }


def _clean_fit_row(row: dict) -> dict:
    """Coerce one fit result. A score that will not parse is not a zero —
    a zero is a judgement, and inventing one would be a lie about the CV."""
    try:
        score = int(round(float(row.get("fit_score"))))
    except (TypeError, ValueError):
        score = None
    if score is not None:
        score = min(100, max(0, score))

    verdict = str(row.get("fit_verdict") or "").strip()[:MAX_VERDICT_CHARS]

    raw_gaps = row.get("cv_gaps")
    if isinstance(raw_gaps, str):
        raw_gaps = [raw_gaps]
    gaps = [
        str(gap).strip()[:MAX_GAP_CHARS]
        for gap in (raw_gaps or []) if str(gap).strip()
    ][:MAX_GAPS]

    return {"fit_score": score, "fit_verdict": verdict, "cv_gaps": gaps}


__all__ = ["LlmEnricher", "LlmRunStatus", "cache_key", "RESULT_FIELDS"]
