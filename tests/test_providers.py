"""Tests for the third-party provider layer.

The property that matters most is the one asserted first and last: a run in
which every provider fails is still a completed run. Everything else here is
about not spending a month's free tier on the first of the month.
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobhunt.providers import REGISTRY, load_providers, run_providers  # noqa: E402
from jobhunt.providers.base import Provider, ProviderConfig, ProviderError  # noqa: E402
from jobhunt.providers.budget import BudgetLedger  # noqa: E402
from jobhunt.providers.generic import GenericProvider, _dig  # noqa: E402
from jobhunt.providers.runner import (  # noqa: E402
    BROKEN, CIRCUIT_BREAKER_FAILURES, DEGRADED, EXHAUSTED, OK, SKIPPED,
)
from jobhunt.providers.theirstack import TheirStack  # noqa: E402
from jobhunt.storage.repository import JobRepository  # noqa: E402


def repo_in(tmp) -> JobRepository:
    return JobRepository(Path(tmp) / "test.db")


def config(name="theirstack", **overrides) -> ProviderConfig:
    base = {"name": name, "enabled": True, "api_key": "k", "api_key_env": "K_API_KEY",
            "monthly_budget": 200, "max_credits_per_run": 10, "priority": 1}
    base.update(overrides)
    return ProviderConfig(**base)


class FakeResponse:
    def __init__(self, payload=None, status=200, text=""):
        self._payload = payload
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = text or ""

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, response=None, raises=None):
        self.response = response
        self.raises = raises
        self.calls = []

    def _record(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.raises:
            raise self.raises
        return self.response

    def post(self, url, **kwargs):
        return self._record(url, **kwargs)

    def get(self, url, **kwargs):
        return self._record(url, **kwargs)


class FakeClient:
    timeout = 25

    def __init__(self, response=None, raises=None):
        self.session = FakeSession(response, raises)


class StubProvider(Provider):
    """Returns or raises whatever the test scripted, one item per call."""

    name = "stub"
    script: list = []

    def fetch(self, allowance):
        outcome = self.script.pop(0) if self.script else []
        if isinstance(outcome, Exception):
            raise outcome
        return list(outcome)[:allowance]


# ── nothing a provider does can fail the run ─────────────────────────────────

def test_a_provider_that_raises_is_degraded_not_fatal():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            StubProvider.script = [ProviderError("auth rejected (401)")] * 5
            report = run_providers([config("stub")], {"stub": StubProvider},
                                   FakeClient(), repo)
            [status] = report.statuses
            assert status.state == BROKEN
            assert report.total_jobs == 0
            assert "401" in status.errors[0]


def test_an_unexpected_exception_is_caught_too():
    """Providers fail in ways their own error type does not cover — a
    ValueError out of a normaliser must not reach the pipeline."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            StubProvider.script = [ValueError("surprise")] * 5
            report = run_providers([config("stub")], {"stub": StubProvider},
                                   FakeClient(), repo)
            assert report.statuses[0].state == BROKEN
            assert "ValueError" in report.statuses[0].errors[0]


def test_every_provider_failing_still_returns_a_usable_report():
    """The whole point: the crawl carries on with the free scrapers."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            class AlwaysDead(Provider):
                def fetch(self, allowance):
                    raise ProviderError("down")

            configs = [config(name, priority=i) for i, name in
                       enumerate(("a", "b", "c"))]
            registry = {name: AlwaysDead for name in ("a", "b", "c")}
            report = run_providers(configs, registry, FakeClient(), repo)

            assert len(report.statuses) == 3
            assert all(s.state == BROKEN for s in report.statuses)
            assert report.jobs == []
            assert not report.any_ran
            assert "down" in report.format()


def test_one_dead_provider_does_not_stop_the_next():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            class Dead(Provider):
                def fetch(self, allowance):
                    raise ProviderError("down")

            class Alive(Provider):
                def fetch(self, allowance):
                    return ["job"]

            report = run_providers(
                [config("dead", priority=1), config("alive", priority=2)],
                {"dead": Dead, "alive": Alive}, FakeClient(), repo)

            states = {s.name: s.state for s in report.statuses}
            assert states["dead"] == BROKEN
            assert states["alive"] == OK
            assert report.total_jobs == 1


# ── circuit breaker ──────────────────────────────────────────────────────────

def test_the_circuit_opens_after_three_consecutive_failures():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            attempts = []

            class Counting(Provider):
                def fetch(self, allowance):
                    attempts.append(1)
                    raise ProviderError("nope")

            report = run_providers([config("c")], {"c": Counting}, FakeClient(), repo)
            assert len(attempts) == CIRCUIT_BREAKER_FAILURES == 3
            assert report.statuses[0].state == BROKEN
            assert "circuit opened" in report.statuses[0].reason


def test_a_provider_that_recovers_before_the_breaker_is_marked_degraded():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            StubProvider.script = [ProviderError("timeout"), ["job1", "job2"]]
            report = run_providers([config("stub")], {"stub": StubProvider},
                                   FakeClient(), repo)
            [status] = report.statuses
            assert status.state == DEGRADED
            assert status.jobs == 2
            assert "recovered" in status.reason


# ── budgets ──────────────────────────────────────────────────────────────────

def test_the_per_run_cap_is_what_reaches_the_provider():
    """A daily run against a 200/month tier must not be able to take 200."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            seen = []

            class Recording(Provider):
                def fetch(self, allowance):
                    seen.append(allowance)
                    return ["job"] * allowance

            run_providers([config("r", monthly_budget=200, max_credits_per_run=6)],
                          {"r": Recording}, FakeClient(), repo)
            assert seen == [6]


def test_credits_accumulate_across_runs_within_the_month():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            class Six(Provider):
                def fetch(self, allowance):
                    return ["job"] * 6

            for _ in range(3):
                run_providers([config("s", max_credits_per_run=6)],
                              {"s": Six}, FakeClient(), repo)
            assert repo.provider_credits_used("s") == 18


def test_an_exhausted_monthly_budget_is_skipped_rather_than_called():
    """Calling and letting the vendor refuse burns the request quota and
    shows up as an outage. It is checked before, not after."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            repo.record_provider_usage("t", credits=200, requests=20)
            called = []

            class Never(Provider):
                def fetch(self, allowance):
                    called.append(1)
                    return []

            report = run_providers([config("t", monthly_budget=200)],
                                   {"t": Never}, FakeClient(), repo)
            assert called == []
            assert report.statuses[0].state == EXHAUSTED
            assert "exhausted" in report.statuses[0].reason


def test_the_allowance_never_exceeds_what_is_left_this_month():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            repo.record_provider_usage("t", credits=197, requests=1)
            ledger = BudgetLedger(repo)
            allowance, reason = ledger.allowance(
                config("t", monthly_budget=200, max_credits_per_run=25))
            assert allowance == 3 and reason == ""


def test_a_failed_call_still_counts_as_a_request():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            StubProvider.script = [ProviderError("429")] * 5
            run_providers([config("stub")], {"stub": StubProvider}, FakeClient(), repo)
            [row] = repo.provider_usage_rows()
            assert row["requests"] == CIRCUIT_BREAKER_FAILURES
            assert row["credits"] == 0        # nothing was returned, nothing charged


# ── toggles ──────────────────────────────────────────────────────────────────

def test_a_disabled_provider_is_never_constructed():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            class Exploding(Provider):
                def __init__(self, *a):
                    raise AssertionError("must not be built")

            report = run_providers([config("x", enabled=False)],
                                   {"x": Exploding}, FakeClient(), repo)
            assert report.statuses[0].state == SKIPPED
            assert "disabled" in report.statuses[0].reason


def test_a_provider_with_no_key_is_skipped_with_the_variable_named():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            report = run_providers(
                [config("t", api_key="", api_key_env="THEIRSTACK_API_KEY")],
                {"t": StubProvider}, FakeClient(), repo)
            assert report.statuses[0].state == SKIPPED
            assert "THEIRSTACK_API_KEY" in report.statuses[0].reason


def test_the_providers_flag_restricts_the_run():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            class One(Provider):
                def fetch(self, allowance):
                    return ["job"]

            report = run_providers([config("a"), config("b")],
                                   {"a": One, "b": One}, FakeClient(), repo,
                                   only=["a"])
            states = {s.name: s.state for s in report.statuses}
            assert states["a"] == OK
            assert states["b"] == SKIPPED
            assert report.total_jobs == 1


def test_free_only_skips_every_paid_provider():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            class One(Provider):
                def fetch(self, allowance):
                    return ["job"]

            report = run_providers(
                [config("paid", paid=True), config("free", paid=False)],
                {"paid": One, "free": One}, FakeClient(), repo, free_only=True)
            states = {s.name: s.state for s in report.statuses}
            assert states["paid"] == SKIPPED
            assert "free-only" in [s for s in report.statuses if s.name == "paid"][0].reason
            assert states["free"] == OK


def test_a_name_with_no_adapter_is_reported_not_crashed():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            report = run_providers([config("nosuch")], {}, FakeClient(), repo)
            assert report.statuses[0].state == DEGRADED
            assert "no adapter" in report.statuses[0].reason


# ── providers.yaml ───────────────────────────────────────────────────────────

YAML = """
providers:
  theirstack:
    enabled: true
    api_key_env: THEIRSTACK_API_KEY
    monthly_budget: 200
    max_credits_per_run: 6
    priority: 1
    options:
      technology: [magento]
"""


def write_yaml(tmp, text=YAML) -> Path:
    path = Path(tmp) / "providers.yaml"
    path.write_text(text)
    return path


def test_the_key_comes_from_the_environment_not_the_file():
    with tempfile.TemporaryDirectory() as td:
        [cfg], note = load_providers(write_yaml(td),
                                     environ={"THEIRSTACK_API_KEY": "secret"})
        assert note == ""
        assert cfg.api_key == "secret"
        assert cfg.options["technology"] == ["magento"]


def test_a_key_written_into_the_file_is_ignored():
    """Silently honouring it would leave someone believing a committed secret
    is the one in play."""
    text = YAML.replace("    monthly_budget: 200",
                        "    api_key: sk-committed-by-mistake\n    monthly_budget: 200")
    with tempfile.TemporaryDirectory() as td:
        [cfg], _ = load_providers(write_yaml(td, text), environ={})
        assert cfg.api_key == ""
        assert not cfg.configured


def test_a_missing_file_disables_providers_without_erroring():
    configs, note = load_providers(Path("/nope/providers.yaml"), environ={})
    assert configs == []
    assert "third-party providers are off" in note


def test_broken_yaml_disables_providers_without_erroring():
    with tempfile.TemporaryDirectory() as td:
        path = write_yaml(td, "providers:\n  - [unclosed\n")
        configs, note = load_providers(path, environ={})
        assert configs == []
        assert note


def test_providers_are_ordered_by_priority():
    text = """
providers:
  b: {enabled: true, priority: 2}
  a: {enabled: true, priority: 9}
  c: {enabled: true, priority: 1}
"""
    with tempfile.TemporaryDirectory() as td:
        configs, _ = load_providers(write_yaml(td, text), environ={})
        assert [c.name for c in configs] == ["c", "b", "a"]


def test_the_shipped_providers_yaml_lists_every_registered_provider():
    configs, note = load_providers(Path(__file__).resolve().parent.parent
                                   / "providers.yaml", environ={})
    assert note == ""
    assert {c.name for c in configs} == set(REGISTRY)
    # TheirStack is enabled in providers.yaml (commit c9c7ed1); all others stay off,
    # and nothing is configured without environment keys.
    assert {c.name for c in configs if c.enabled} == {"theirstack"}
    assert all(not c.configured for c in configs)


# ── TheirStack ───────────────────────────────────────────────────────────────

def theirstack_payload():
    return {"data": [{
        "job_title": "Senior Magento Developer",
        "company_object": {"name": "Acme Commerce"},
        "url": "https://acme.example/jobs/1",
        "location": "Austin, TX",
        "description": "magento 2 adobe commerce php",
        "date_posted": "2026-08-01",
        "technology_slugs": ["magento", "php"],
        "remote": True,
        "salary_string": "$130,000-$160,000",
        "seniority": "senior",
    }]}


def test_theirstack_asks_for_the_technology_filter():
    """The technology filter is the reason this provider is first."""
    client = FakeClient(FakeResponse(theirstack_payload()))
    cfg = config(options={"technology": ["magento"], "countries": ["US"], "limit": 6})
    TheirStack(cfg, client).fetch(6)

    _, kwargs = client.session.calls[0]
    assert kwargs["json"]["job_technology_slug_or"] == ["magento"]
    assert kwargs["json"]["job_country_code_or"] == ["US"]
    assert kwargs["headers"]["Authorization"] == "Bearer k"


def test_theirstack_normalises_into_the_job_schema():
    client = FakeClient(FakeResponse(theirstack_payload()))
    [job] = TheirStack(config(), client).fetch(10)

    assert job.title == "Senior Magento Developer"
    assert job.company == "Acme Commerce"
    assert job.url == "https://acme.example/jobs/1"
    assert job.provider == "theirstack"          # the Provider column
    assert job.remote_policy == "Remote"
    assert job.salary == "$130,000-$160,000"
    assert job.seniority == "Senior"
    assert job.posted_at is not None


def test_the_allowance_beats_a_careless_limit_in_the_config():
    """One `limit: 500` in a yaml file would otherwise be the whole month."""
    client = FakeClient(FakeResponse({"data": []}))
    TheirStack(config(options={"limit": 500}), client).fetch(6)
    _, kwargs = client.session.calls[0]
    assert kwargs["json"]["limit"] == 6


def test_theirstack_reports_auth_failure_in_words():
    client = FakeClient(FakeResponse({"detail": "invalid token"}, status=401))
    try:
        TheirStack(config(), client).fetch(10)
    except ProviderError as exc:
        assert "auth rejected" in str(exc) and "THEIRSTACK_API_KEY" in str(exc)
    else:
        raise AssertionError("should have raised")


def test_a_changed_schema_is_a_named_failure_not_a_silent_zero():
    """Returning [] here would read as 'no Magento jobs this week', which is
    a very different thing from 'they renamed the response'."""
    client = FakeClient(FakeResponse({"items": []}))
    try:
        TheirStack(config(), client).fetch(10)
    except ProviderError as exc:
        assert "schema may have changed" in str(exc)
    else:
        raise AssertionError("should have raised")


def test_html_instead_of_json_is_a_named_failure():
    client = FakeClient(FakeResponse(None, status=200, text="<html>maintenance</html>"))
    try:
        TheirStack(config(), client).fetch(10)
    except ProviderError as exc:
        assert "not JSON" in str(exc)
    else:
        raise AssertionError("should have raised")


# ── the config-driven providers ──────────────────────────────────────────────

def test_the_generic_mapper_reads_a_configured_field_map():
    class Custom(GenericProvider):
        name = "custom"
        default_url = "https://example.com/jobs"
        default_results_path = "payload"

    client = FakeClient(FakeResponse({"payload": [{
        "position": "PHP Engineer",
        "employer": {"name": "Acme"},
        "link": "https://example.com/1",
        "text": "php laravel",
    }]}))
    cfg = config("custom", field_map={"title": "position", "company": "employer.name",
                                      "url": "link", "description": "text"})
    [job] = Custom(cfg, client).fetch(10)

    assert job.title == "PHP Engineer"
    assert job.company == "Acme"
    assert job.provider == "custom"


def test_the_generic_mapper_falls_back_through_candidate_keys():
    assert _dig({"title": "A"}, ["job_title", "title"]) == "A"
    assert _dig({"company": {"name": "Acme"}}, ["company"]) == "Acme"
    assert _dig({}, ["nothing"]) == ""


def test_a_wrong_results_path_says_so_rather_than_returning_nothing():
    class Custom(GenericProvider):
        name = "custom"
        default_url = "https://example.com/jobs"
        default_results_path = "data"

    client = FakeClient(FakeResponse({"jobs": []}))
    try:
        Custom(config("custom"), client).fetch(10)
    except ProviderError as exc:
        assert "results_path" in str(exc)
    else:
        raise AssertionError("should have raised")


def test_rapidapi_auth_sends_the_headers_that_vendor_wants():
    class Custom(GenericProvider):
        name = "custom"
        default_url = "https://example.com/jobs"
        default_auth = "rapidapi"

    client = FakeClient(FakeResponse([]))
    cfg = config("custom", options={"auth": "rapidapi",
                                    "rapidapi_host": "x.p.rapidapi.com"})
    Custom(cfg, client).fetch(10)
    _, kwargs = client.session.calls[0]
    assert kwargs["headers"]["X-RapidAPI-Key"] == "k"
    assert kwargs["headers"]["X-RapidAPI-Host"] == "x.p.rapidapi.com"
    # Auth settings must not leak into the query string.
    assert "auth" not in kwargs["params"]
    assert "rapidapi_host" not in kwargs["params"]


def test_a_network_error_becomes_a_provider_error():
    class Custom(GenericProvider):
        name = "custom"
        default_url = "https://example.com/jobs"

    client = FakeClient(raises=OSError("connection reset"))
    try:
        Custom(config("custom"), client).fetch(10)
    except ProviderError as exc:
        assert "OSError" in str(exc)
    else:
        raise AssertionError("should have raised")
