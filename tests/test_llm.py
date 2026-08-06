"""Tests for the optional LLM layer.

Nothing here touches the network. The two properties that matter most are
that a job is never lost to a bad reply, and that the same job never costs
twice — both are asserted directly.
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobhunt.config import LlmSettings, Settings  # noqa: E402
from jobhunt.domain.scoring import enrich, score  # noqa: E402
from jobhunt.llm.client import LlmError, estimate_tokens  # noqa: E402
from jobhunt.llm.enrich import LlmEnricher, _parse, cache_key  # noqa: E402
from jobhunt.llm.prompts import (  # noqa: E402
    DESCRIPTION_LIMIT, PROMPT_VERSION, TASK, build_messages,
)
from jobhunt.models import make_job  # noqa: E402
from jobhunt.storage.repository import JobRepository  # noqa: E402


def build(title="Senior PHP Developer", body="php laravel remote", company="Acme"):
    return enrich(make_job("Djinni", title, company, "https://example.com/job",
                           "Remote", body, "", ""))


def settings(**overrides) -> LlmSettings:
    base = {"api_key": "test-key", "model": "test/model", "batch_size": 10,
            "daily_cap_usd": 1.0, "min_confidence": 0.5}
    base.update(overrides)
    return LlmSettings(**base)


def repo_in(tmp) -> JobRepository:
    return JobRepository(Path(tmp) / "test.db")


class FakeClient:
    """Stands in for the OpenRouter client. Replies come from a script."""

    def __init__(self, replies, cost=0.001):
        self.replies = list(replies)
        self.cost = cost
        self.calls = []

    def chat(self, messages, json_only=True):
        self.calls.append(messages)
        reply = self.replies.pop(0) if self.replies else "{}"
        if isinstance(reply, Exception):
            raise reply
        return reply, {"prompt_tokens": 1000, "completion_tokens": 100, "cost": self.cost}


def run_enricher(repo, jobs, replies, **overrides):
    """Wire an enricher to a scripted client and run it."""
    enricher = LlmEnricher(settings(**overrides), repo, http=None)
    enricher._client = FakeClient(replies)
    status = enricher.enrich(jobs)
    return status, enricher._client


def reply_for(jobs, track="DevOps", confidence=0.9, **fields):
    rows = []
    for index, _ in enumerate(jobs, start=1):
        row = {"id": index, "track": track, "confidence": confidence,
               "real_location": "US only", "remote_policy": "Remote",
               "salary": "Not stated", "seniority": "Senior",
               "visa": "No sponsorship"}
        row.update(fields)
        rows.append(row)
    return json.dumps({"results": rows})


# ── the layer is optional ────────────────────────────────────────────────────

def test_no_key_means_the_layer_does_nothing_at_all():
    """The whole promise of 'optional': without a key the crawler scores
    exactly as it did before this existed."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            before = (job.track, job.score)

            enricher = LlmEnricher(LlmSettings(api_key=""), repo, http=None)
            enricher._client = FakeClient(["should never be called"])
            status = enricher.enrich([job])

            assert not status.enabled
            assert "OPENROUTER_API_KEY" in status.skipped_reason
            assert (job.track, job.score) == before
            assert job.llm_track == "" and job.real_location == ""
            assert enricher._client.calls == []


def test_the_layer_can_be_switched_off_with_a_key_present():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            status = LlmEnricher(settings(enabled=False), repo, None).enrich([build()])
            assert not status.enabled
            assert "JOBHUNT_LLM=0" in status.skipped_reason


def test_the_keyword_answer_is_kept_even_when_the_layer_is_off():
    """The comparison columns have to be populated either way."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            LlmEnricher(LlmSettings(api_key=""), repo, None).enrich([job])
            assert job.keyword_track == job.track
            assert job.keyword_score == job.score


# ── stage one loosens for recall, but only for the LLM ───────────────────────

def test_recall_mode_admits_what_the_title_gate_rejects():
    job = make_job("Djinni", "Senior Backend Engineer", "Acme", "https://x",
                   "Remote", "we run kubernetes, terraform and ci/cd", "", "")
    assert score(job, recall=False)[0] != "DevOps"     # today's behaviour
    assert score(job, recall=True)[0] == "DevOps"      # the LLM will judge it


def test_recall_mode_does_not_disable_the_title_blocklist():
    """Loosening is for the core-keyword gate only. Sending HR roles to a
    paid model is exactly the cost this pipeline exists to avoid."""
    job = make_job("Djinni", "Senior HR Lifecycle Specialist", "Acme",
                   "https://x", "Remote", "we use llm and rag tooling", "", "")
    assert score(job, recall=True)[0] is None


def test_strict_mode_is_untouched():
    """Every pre-LLM assertion about scoring still has to hold by default."""
    job = make_job("Djinni", "Senior Frontend Engineer", "Acme", "https://x",
                   "Remote", "our platform runs on kubernetes with terraform", "", "")
    assert score(job)[0] != "DevOps"
    assert score(job)[0] == score(job, recall=False)[0]


# ── batching and never sending an unfiltered crawl ───────────────────────────

def test_jobs_are_batched_at_the_configured_size():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            jobs = [build(title=f"PHP Developer {n}") for n in range(25)]
            replies = [reply_for(jobs[0:10]), reply_for(jobs[10:20]), reply_for(jobs[20:25])]
            status, client = run_enricher(repo, jobs, replies, batch_size=10)

            assert status.requests == 3
            assert len(client.calls) == 3
            assert status.enriched == 25


def test_a_batch_carries_every_posting_it_claims_to():
    jobs = [build(title=f"PHP Developer {n}") for n in range(3)]
    messages = build_messages(jobs)
    prompt = messages[-1]["content"]
    for n in range(3):
        assert f"POSTING {n + 1}" in prompt
        assert f"PHP Developer {n}" in prompt


def test_the_description_reaches_the_model_in_full():
    """The country restriction this is meant to find lives near the end of the
    body, so trimming to a snippet would defeat the most valuable field."""
    body = "x" * 5000 + " REMOTE BUT US ONLY"
    job = build(body=body)
    prompt = build_messages([job])[-1]["content"]
    assert len(job.description) <= DESCRIPTION_LIMIT
    assert job.description in prompt


# ── caching ──────────────────────────────────────────────────────────────────

def test_the_same_job_is_never_paid_for_twice():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            first, client = run_enricher(repo, [job], [reply_for([job])])
            assert first.requests == 1 and first.cached == 0

            again = build()          # same posting, next morning's crawl
            second, client2 = run_enricher(repo, [again], ["MUST NOT BE CALLED"])

            assert second.requests == 0
            assert second.cached == 1
            assert client2.calls == []
            assert again.llm_track == job.llm_track
            assert again.real_location == job.real_location


def test_a_cached_answer_is_identical_not_merely_similar():
    """Stability is half the point of the cache: the same posting must not
    come back classified differently tomorrow."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            run_enricher(repo, [job], [reply_for([job], track="DevOps", confidence=0.91)])

            other = build()
            run_enricher(repo, [other],
                         [reply_for([other], track="AI Automation", confidence=0.2)])

            assert other.llm_track == "DevOps"
            assert other.llm_confidence == 0.91


def test_bumping_the_prompt_version_invalidates_the_cache():
    assert cache_key("fp", "m", 1, TASK) != cache_key("fp", "m", 2, TASK)
    assert cache_key("fp", "m", 1, TASK) == cache_key("fp", "m", 1, TASK)


def test_the_cache_key_separates_models_and_tasks():
    assert cache_key("fp", "model-a", 1, TASK) != cache_key("fp", "model-b", 1, TASK)
    assert cache_key("fp", "m", 1, "classify") != cache_key("fp", "m", 1, "extract")


# ── malformed replies never drop a job ───────────────────────────────────────

def test_a_broken_reply_is_retried_once_then_falls_back():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            keyword_track = job.track
            status, client = run_enricher(repo, [job], ["not json at all", "still not json"])

            assert status.retries == 1
            assert len(client.calls) == 2
            assert status.fallback == 1
            assert job.track == keyword_track       # the job survives, unchanged
            assert "fallback" in job.llm_status


def test_a_retry_that_succeeds_is_used():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            status, _ = run_enricher(repo, [job], ["```garbage", reply_for([job])])
            assert status.retries == 1
            assert status.enriched == 1
            assert job.llm_track == "DevOps"


def test_a_posting_missing_from_the_reply_is_never_silently_dropped():
    """The reply parses, but the model skipped one. That job still has to come
    out of the pipeline with its keyword score intact."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            jobs = [build(title="PHP Developer A"), build(title="PHP Developer B")]
            partial = json.dumps({"results": [
                {"id": 1, "track": "PHP / Laravel", "confidence": 0.9,
                 "real_location": "US only", "remote_policy": "Remote",
                 "salary": "Not stated", "seniority": "Senior", "visa": "Not stated"},
            ]})
            status, _ = run_enricher(repo, jobs, [partial])

            assert status.enriched == 1
            assert status.fallback == 1
            assert jobs[1].track is not None            # still reportable
            assert "omitted" in jobs[1].llm_status


def test_a_transport_failure_falls_back_without_retrying_into_it():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            jobs = [build(), build(title="DevOps Engineer")]
            status, client = run_enricher(repo, jobs, [LlmError("HTTP 402: no credit")])

            assert len(client.calls) == 1        # no point retrying a dead key
            assert status.fallback == 2
            assert status.enriched == 0
            assert all(job.track is not None for job in jobs)
            assert "402" in status.errors[0]


def test_a_fenced_reply_still_parses():
    results = _parse('```json\n{"results":[{"id":1,"track":"DevOps"}]}\n```', 1)
    assert results is not None and results[1]["track"] == "DevOps"


def test_parse_rejects_the_wrong_shape_rather_than_guessing():
    for bad in ("", "null", "[]", '{"results": []}', '{"jobs": [1,2]}', "not json"):
        assert _parse(bad, 3) is None


def test_parse_drops_ids_that_were_never_sent():
    """A hallucinated posting 9 in a batch of 2 must not become a result."""
    results = _parse('{"results":[{"id":1,"track":"DevOps"},{"id":9,"track":"DevOps"}]}', 2)
    assert set(results) == {1}


def test_an_unknown_track_becomes_none_not_a_new_track():
    results = _parse('{"results":[{"id":1,"track":"Rust Wizardry","confidence":0.99}]}', 1)
    assert results[1]["track"] == "None"


def test_missing_fields_become_not_stated_rather_than_empty():
    results = _parse('{"results":[{"id":1,"track":"DevOps","confidence":0.8}]}', 1)
    row = results[1]
    assert row["salary"] == "Not stated"
    assert row["visa"] == "Not stated"
    assert row["remote_policy"] == "Unclear"
    assert row["seniority"] == "Not stated"


def test_confidence_is_clamped_to_a_probability():
    high = _parse('{"results":[{"id":1,"track":"DevOps","confidence":7}]}', 1)
    low = _parse('{"results":[{"id":1,"track":"DevOps","confidence":-2}]}', 1)
    junk = _parse('{"results":[{"id":1,"track":"DevOps","confidence":"very"}]}', 1)
    assert high[1]["confidence"] == 1.0
    assert low[1]["confidence"] == 0.0
    assert junk[1]["confidence"] == 0.0


# ── confidence gating ────────────────────────────────────────────────────────

def test_a_confident_verdict_replaces_the_keyword_track():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build(title="Senior PHP Developer")
            run_enricher(repo, [job], [reply_for([job], track="DevOps", confidence=0.95)])
            assert job.track == "DevOps"
            assert job.keyword_track == "PHP / Laravel"      # kept for comparison


def test_a_hesitant_verdict_leaves_the_keyword_track_alone():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build(title="Senior PHP Developer")
            run_enricher(repo, [job], [reply_for([job], track="DevOps", confidence=0.2)],
                         min_confidence=0.5)
            assert job.track == "PHP / Laravel"
            assert job.llm_track == "DevOps"       # recorded, just not acted on


def test_a_verdict_of_none_does_not_erase_the_track():
    """The model saying "None" is worth seeing, but acting on it is a
    different decision from labelling and is not taken here."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            run_enricher(repo, [job], [reply_for([job], track="None", confidence=0.99)])
            assert job.track == "PHP / Laravel"
            assert job.llm_track == "None"


# ── the daily cap ────────────────────────────────────────────────────────────

def test_spending_stops_at_the_cap_and_the_run_finishes_on_keywords():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            jobs = [build(title=f"PHP Developer {n}") for n in range(30)]
            replies = [reply_for(jobs[0:10]), reply_for(jobs[10:20]), reply_for(jobs[20:30])]
            # Each batch costs $0.40, so the third must not be sent.
            enricher = LlmEnricher(settings(batch_size=10, daily_cap_usd=0.75),
                                   repo, http=None)
            enricher._client = FakeClient(replies, cost=0.40)
            status = enricher.enrich(jobs)

            assert status.budget_stopped
            assert status.requests == 2
            assert status.enriched == 20
            assert status.fallback == 10
            # The jobs beyond the cap are still reported, on keyword scores.
            assert all(job.track is not None for job in jobs[20:])


def test_yesterdays_spend_does_not_count_against_today():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            repo.record_llm_call(model="m", task=TASK, batch_size=10,
                                 prompt_tokens=1, completion_tokens=1, cost=99.0)
            repo.conn.execute("UPDATE llm_calls SET day = '2020-01-01'")
            repo.conn.commit()
            assert repo.llm_spend_today() == 0.0


def test_every_request_is_written_to_the_ledger():
    """The cap is enforced by summing the ledger, so a request that is not
    recorded is a request that does not count."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            run_enricher(repo, [job], [reply_for([job])])
            assert abs(repo.llm_spend_today() - 0.001) < 1e-9
            [row] = repo.llm_spend_summary(7)
            assert row["requests"] == 1 and row["failures"] == 0


def test_a_failed_request_is_recorded_too():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            run_enricher(repo, [build()], [LlmError("boom")])
            [row] = repo.llm_spend_summary(7)
            assert row["failures"] == 1


# ── estimation ───────────────────────────────────────────────────────────────

def test_token_estimate_scales_with_text():
    assert estimate_tokens("") >= 0
    assert estimate_tokens("x" * 4000) > estimate_tokens("x" * 400)


def test_prompt_version_is_an_integer_that_can_be_bumped():
    assert isinstance(PROMPT_VERSION, int) and PROMPT_VERSION >= 1


# ── CV loading ───────────────────────────────────────────────────────────────

from jobhunt.llm.cv import Cv, load_cv  # noqa: E402
from jobhunt.llm.prompts import (  # noqa: E402
    TASK_COVER, TASK_FIT, build_cover_messages, build_fit_messages,
    prompt_version,
)


def write_cv(tmp, text="8 years Magento 2. Led a 40-person migration.") -> Path:
    path = Path(tmp) / "cv.md"
    path.write_text(text)
    return path


def fit_reply(jobs, score=72, verdict="8 years Magento against their stack",
              gaps=("Kubernetes",)):
    rows = [{"id": i, "fit_score": score, "fit_verdict": verdict,
             "cv_gaps": list(gaps)} for i, _ in enumerate(jobs, start=1)]
    return json.dumps({"results": rows})


def test_a_missing_cv_disables_fit_scoring_without_failing_the_run():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient([reply_for([job])])
            status = enricher.enrich([job], cv=load_cv(Path(td) / "nope.md"))

            assert status.enriched == 1          # classification still happened
            assert status.fit_scored == 0
            assert job.fit_score is None
            assert "no CV at" in status.fit_skipped_reason


def test_a_pdf_is_refused_with_an_instruction_rather_than_parsed():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "cv.pdf"
        path.write_bytes(b"%PDF-1.4 binary junk")
        cv = load_cv(path)
        assert not cv.loaded
        assert ".md or .txt" in cv.error


def test_the_cv_is_read_once_and_hashed():
    with tempfile.TemporaryDirectory() as td:
        cv = load_cv(write_cv(td))
        assert cv.loaded and cv.digest
        assert load_cv(write_cv(td)).digest == cv.digest
        assert load_cv(write_cv(td, "different CV")).digest != cv.digest


def test_fit_scoring_populates_the_three_columns():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            job = build()
            cv = load_cv(write_cv(td))
            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient([reply_for([job]), fit_reply([job])])
            status = enricher.enrich([job], cv=cv)

            assert status.fit_scored == 1
            assert job.fit_score == 72
            assert job.fit_verdict.startswith("8 years Magento")
            assert job.cv_gaps == ["Kubernetes"]


def test_the_cv_is_sent_once_per_batch_not_once_per_job():
    """This is most of why batching pays for itself on the fit task."""
    jobs = [build(title=f"PHP Developer {n}") for n in range(5)]
    prompt = build_fit_messages(jobs, "MY CV TEXT")[-1]["content"]
    assert prompt.count("MY CV TEXT") == 1
    assert prompt.count("--- POSTING") == 5


def test_editing_the_cv_invalidates_cached_fit_scores():
    """Otherwise a re-run answers about a document that no longer exists."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            first = load_cv(write_cv(td, "old CV"))
            job = build()
            e1 = LlmEnricher(settings(), repo, http=None)
            e1._client = FakeClient([reply_for([job]), fit_reply([job], score=40)])
            e1.enrich([job], cv=first)
            assert job.fit_score == 40

            edited = load_cv(write_cv(td, "new CV with far more Magento"))
            again = build()
            e2 = LlmEnricher(settings(), repo, http=None)
            e2._client = FakeClient([fit_reply([again], score=88)])
            status = e2.enrich([again], cv=edited)

            assert again.fit_score == 88          # rescored, not served stale
            assert status.fit_cached == 0


def test_an_unchanged_cv_serves_fit_scores_from_cache():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cv = load_cv(write_cv(td))
            job = build()
            e1 = LlmEnricher(settings(), repo, http=None)
            e1._client = FakeClient([reply_for([job]), fit_reply([job])])
            e1.enrich([job], cv=cv)

            again = build()
            e2 = LlmEnricher(settings(), repo, http=None)
            e2._client = FakeClient(["MUST NOT BE CALLED"])
            status = e2.enrich([again], cv=cv)

            assert e2._client.calls == []
            assert status.fit_cached == 1
            assert again.fit_score == 72


def test_a_broken_fit_reply_leaves_the_job_reportable():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cv = load_cv(write_cv(td))
            job = build()
            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient(
                [reply_for([job]), "not json", "still not json"])
            status = enricher.enrich([job], cv=cv)

            assert job.fit_score is None
            assert job.track is not None          # still in the run
            assert status.fallback == 1


def test_an_unscoreable_fit_is_none_not_zero():
    """0 is a verdict — "wrong role entirely" — and inventing one would be a
    lie about the CV."""
    from jobhunt.llm.enrich import _clean_fit_row
    assert _clean_fit_row({"fit_score": "unknown"})["fit_score"] is None
    assert _clean_fit_row({"fit_score": 0})["fit_score"] == 0


def test_fit_scores_are_clamped_to_the_scale():
    from jobhunt.llm.enrich import _clean_fit_row
    assert _clean_fit_row({"fit_score": 900})["fit_score"] == 100
    assert _clean_fit_row({"fit_score": -5})["fit_score"] == 0


def test_gaps_are_trimmed_to_a_short_list():
    from jobhunt.llm.enrich import MAX_GAPS, _clean_fit_row
    row = _clean_fit_row({"fit_score": 50, "cv_gaps": [f"gap {n}" for n in range(20)]})
    assert len(row["cv_gaps"]) == MAX_GAPS
    # A model that returns one string instead of a list is not a failure.
    assert _clean_fit_row({"fit_score": 50, "cv_gaps": "Kubernetes"})["cv_gaps"] == ["Kubernetes"]


# ── the priority sort ────────────────────────────────────────────────────────

def test_fit_score_leads_the_sort_when_it_is_present():
    from jobhunt.domain.scoring import priority_score, sort_jobs
    weak, strong = build(title="PHP Developer A"), build(title="PHP Developer B")
    weak.score, strong.score = 90, 10        # keywords say the opposite
    weak.fit_score, strong.fit_score = 20, 95

    assert priority_score(strong) > priority_score(weak)
    assert sort_jobs([weak, strong])[0] is strong


def test_a_job_without_a_fit_score_falls_back_to_its_keyword_rank():
    from jobhunt.domain.scoring import effective_score, priority_score
    job = build()
    job.score = 60
    assert job.fit_score is None
    assert priority_score(job) == min(effective_score(job), 100.0)


def test_scored_and_unscored_jobs_sort_together_sensibly():
    """Existing rows have no fit score and must not all sink to the bottom."""
    from jobhunt.domain.scoring import sort_jobs
    unscored = build(title="PHP Developer old")
    unscored.score = 80                       # a strong keyword match
    poor_fit = build(title="PHP Developer new")
    poor_fit.score, poor_fit.fit_score = 80, 15

    order = sort_jobs([poor_fit, unscored])
    assert order[0] is unscored               # 80 beats a fit of 15


def test_the_sort_is_unchanged_when_nothing_has_a_fit_score():
    from jobhunt.domain.scoring import sort_jobs
    jobs = []
    for n, points in enumerate((10, 90, 50)):
        job = build(title=f"PHP Developer {n}")
        job.score = points
        jobs.append(job)
    assert [j.score for j in sort_jobs(jobs)] == [90, 50, 10]


# ── cover notes ──────────────────────────────────────────────────────────────

def test_a_cover_note_is_three_sentences_from_the_model():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cv = load_cv(write_cv(td))
            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient([json.dumps({
                "cover_note": "One. Two. Three.",
                "missing_number": False, "missing_company_hook": False})])
            result = enricher.cover_note(build(), cv)

            assert result["cover_note"] == "One. Two. Three."
            assert not result.get("error")


def test_a_cover_note_is_never_written_to_a_job_field():
    """It is printed on demand; nothing about it reaches the sheet."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cv = load_cv(write_cv(td))
            job = build()
            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient([json.dumps({"cover_note": "A. B. C."})])
            enricher.cover_note(job, cv)

            assert not hasattr(job, "cover_note")
            assert job.fit_verdict == ""


def test_the_same_cover_note_is_not_paid_for_twice():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cv = load_cv(write_cv(td))
            job = build()
            e1 = LlmEnricher(settings(), repo, http=None)
            e1._client = FakeClient([json.dumps({"cover_note": "A. B. C."})])
            e1.cover_note(job, cv)

            e2 = LlmEnricher(settings(), repo, http=None)
            e2._client = FakeClient(["MUST NOT BE CALLED"])
            again = e2.cover_note(build(), cv)

            assert e2._client.calls == []
            assert again["cover_note"] == "A. B. C."
            assert again["cached"]


def test_a_cover_note_without_a_cv_explains_itself():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            result = LlmEnricher(settings(), repo, None).cover_note(build(), Cv())
            assert "error" in result


def test_the_cover_prompt_asks_for_a_number_and_a_company_hook():
    prompt = build_cover_messages(build(), "MY CV")[-1]["content"]
    assert "concrete number" in prompt
    assert "missing_number" in prompt
    assert "missing_company_hook" in prompt
    assert "MY CV" in prompt


def test_each_task_is_versioned_and_cached_separately():
    assert prompt_version(TASK) >= 1
    assert prompt_version(TASK_FIT) >= 1
    assert cache_key("fp", "m", 1, TASK) != cache_key("fp", "m", 1, TASK_FIT)
    # Two CVs, two rows.
    assert (cache_key("fp", "m", 1, TASK_FIT, "cv-a")
            != cache_key("fp", "m", 1, TASK_FIT, "cv-b"))


def test_the_daily_cap_also_stops_fit_scoring():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cv = load_cv(write_cv(td))
            jobs = [build(title=f"PHP Developer {n}") for n in range(10)]
            enricher = LlmEnricher(settings(batch_size=10, daily_cap_usd=0.5),
                                   repo, http=None)
            # Classification costs the whole cap; fit never gets to run.
            enricher._client = FakeClient([reply_for(jobs)], cost=0.5)
            status = enricher.enrich(jobs, cv=cv)

            assert status.enriched == 10
            assert status.fit_scored == 0
            assert status.budget_stopped
            assert all(job.track is not None for job in jobs)


# ── per-track CVs ────────────────────────────────────────────────────────────

from jobhunt.llm.cv import DEFAULT_SLUG, TRACK_SLUGS, CvSet, load_cv_set  # noqa: E402


def cv_dir_with(tmp, **files) -> Path:
    directory = Path(tmp) / "cv"
    directory.mkdir(exist_ok=True)
    for slug, text in files.items():
        (directory / f"{slug}.md").write_text(text)
    return directory


def test_each_track_gets_its_own_cv():
    with tempfile.TemporaryDirectory() as td:
        d = cv_dir_with(td, magento="magento CV", php="php CV", devops="devops CV")
        cvs = load_cv_set(d)

        assert cvs.for_track("Magento 2").text == "magento CV"
        assert cvs.for_track("PHP / Laravel").text == "php CV"
        assert cvs.for_track("DevOps").text == "devops CV"


def test_a_track_with_no_cv_is_never_given_another_tracks():
    """The whole reason for splitting them. A plausible 74 produced from the
    wrong document is worse than a blank."""
    with tempfile.TemporaryDirectory() as td:
        cvs = load_cv_set(cv_dir_with(td, magento="magento CV", php="php CV"))
        assert cvs.for_track("AI Automation") is None
        assert cvs.for_track("DevOps") is None
        assert "no ai.md" in cvs.missing_for("AI Automation")


def test_an_explicit_default_cv_covers_the_gaps():
    with tempfile.TemporaryDirectory() as td:
        cvs = load_cv_set(cv_dir_with(td, magento="magento CV", default="general CV"))
        assert cvs.for_track("Magento 2").text == "magento CV"
        assert cvs.for_track("DevOps").text == "general CV"


def test_a_single_cv_path_still_covers_every_track():
    """Backwards compatibility: the pre-split configuration keeps working."""
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "cv.md"
        path.write_text("one CV")
        cvs = load_cv_set(cv_dir=None, cv_path=path)

        assert cvs.single
        for track in TRACK_SLUGS:
            assert cvs.for_track(track).text == "one CV"


def test_an_explicit_path_overrides_the_directory():
    with tempfile.TemporaryDirectory() as td:
        d = cv_dir_with(td, magento="magento CV")
        path = Path(td) / "override.md"
        path.write_text("override CV")
        cvs = load_cv_set(cv_dir=d, cv_path=path)
        assert cvs.for_track("Magento 2").text == "override CV"


def test_an_empty_or_missing_directory_explains_itself():
    with tempfile.TemporaryDirectory() as td:
        assert "no CV directory" in load_cv_set(Path(td) / "nope").error
        (Path(td) / "cv").mkdir()
        assert "none of" in load_cv_set(Path(td) / "cv").error


def test_every_track_has_a_filename_safe_slug():
    from jobhunt.domain.tracks import TRACKS
    assert set(TRACK_SLUGS) == set(TRACKS)
    for slug in TRACK_SLUGS.values():
        assert slug == slug.lower() and "/" not in slug and " " not in slug


def test_a_batch_never_mixes_two_cvs():
    """One request carries one CV, so postings must be grouped by track.

    The sentinels are deliberately meaningless strings: the fit prompt itself
    contains the phrase "a brilliant PHP CV", so a marker like "PHP CV" would
    match the instructions rather than the document under test.
    """
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cvs = load_cv_set(cv_dir_with(td, magento="SENTINEL-ALPHA",
                                          php="SENTINEL-BETA"))
            magento = build(title="Magento 2 Developer", body="magento 2 adobe commerce")
            php = build(title="Senior PHP Developer", body="php laravel")

            enricher = LlmEnricher(settings(batch_size=10), repo, http=None)
            enricher._client = FakeClient([
                reply_for([magento, php], track="None", confidence=0.1),
                fit_reply([magento]), fit_reply([php]),
            ])
            status = enricher.enrich([magento, php], cv=cvs)

            assert status.fit_scored == 2
            # Two fit requests, not one, and each carried exactly one CV.
            fit_prompts = [c[-1]["content"] for c in enricher._client.calls[1:]]
            assert len(fit_prompts) == 2
            for prompt in fit_prompts:
                assert ("SENTINEL-ALPHA" in prompt) != ("SENTINEL-BETA" in prompt)


def test_unscored_jobs_are_counted_and_named():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cvs = load_cv_set(cv_dir_with(td, php="SENTINEL-BETA"))
            php = build(title="Senior PHP Developer", body="php laravel")
            devops = build(title="DevOps Engineer", body="kubernetes terraform devops")

            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient([
                reply_for([php, devops], track="None", confidence=0.1),
                fit_reply([php]),
            ])
            status = enricher.enrich([php, devops], cv=cvs)

            assert status.fit_scored == 1
            assert status.fit_unscored == 1
            assert "DevOps" in status.fit_missing
            assert devops.fit_score is None
            assert devops.track is not None          # still reported


def test_two_cvs_get_two_cache_keys_for_one_job():
    """Otherwise re-running after moving a job between tracks would serve the
    score from the wrong CV."""
    a = cache_key("fp", "m", 1, TASK_FIT, "digest-magento")
    b = cache_key("fp", "m", 1, TASK_FIT, "digest-php")
    assert a != b


def test_the_cover_note_uses_the_track_s_own_cv():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cvs = load_cv_set(cv_dir_with(td, magento="SENTINEL-ALPHA",
                                          php="SENTINEL-BETA"))
            job = build(title="Magento 2 Developer", body="magento 2 adobe commerce")
            job.track = "Magento 2"

            enricher = LlmEnricher(settings(), repo, http=None)
            enricher._client = FakeClient([json.dumps({"cover_note": "A. B. C."})])
            enricher.cover_note(job, cvs)

            prompt = enricher._client.calls[0][-1]["content"]
            assert "SENTINEL-ALPHA" in prompt and "SENTINEL-BETA" not in prompt


def test_a_cover_note_for_a_track_with_no_cv_says_so():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            cvs = load_cv_set(cv_dir_with(td, magento="SENTINEL-ALPHA"))
            job = build(title="DevOps Engineer", body="kubernetes terraform devops")
            job.track = "DevOps"
            result = LlmEnricher(settings(), repo, None).cover_note(job, cvs)
            assert "no devops.md" in result.get("error", "")


def test_the_real_cv_directory_covers_magento_and_php():
    """The two CVs actually written for this project load and are distinct."""
    cvs = load_cv_set(Path(__file__).resolve().parent.parent / "cv")
    if not cvs.loaded:
        return                                    # not present on a fresh clone
    magento, php = cvs.for_track("Magento 2"), cvs.for_track("PHP / Laravel")
    assert magento is not None and php is not None
    assert magento.digest != php.digest
