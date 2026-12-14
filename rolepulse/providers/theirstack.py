"""TheirStack — the one that matters.

Its selling point here is the technology filter: asking for postings that
mention target technologies (PHP, Laravel, Kubernetes) specifically is far better
targeting than any keyword crawl, and on a 200-credit free tier targeting is
the whole game.

Credits are charged per job returned, so `limit` is not a convenience — it is
the spend control. The runner's allowance is passed straight through to it.
"""

from ..models import Job, make_job
from .base import Provider, ProviderError

SEARCH_URL = "https://api.theirstack.com/v1/jobs/search"


class TheirStack(Provider):
    name = "theirstack"
    credits_per_job = 1

    def fetch(self, allowance: int) -> list:
        if allowance <= 0:
            return []

        options = self.config.options or {}
        # The allowance is the ceiling no matter what the config asks for:
        # one careless limit: 500 in a yaml file would be the whole month.
        limit = min(int(options.get("limit", allowance) or allowance), allowance)

        body = {
            "page": 0,
            "limit": limit,
            "posted_at_max_age_days": int(options.get("posted_within_days", 7)),
            "blur_company_data": False,
            "include_total_results": False,
        }

        technologies = _as_list(options.get("technology"))
        if technologies:
            body["job_technology_slug_or"] = technologies
        countries = _as_list(options.get("countries"))
        if countries:
            body["job_country_code_or"] = countries
        titles = _as_list(options.get("title_contains"))
        if titles:
            body["job_title_or"] = titles
        if options.get("remote") is not None:
            body["remote"] = bool(options["remote"])

        url = self.config.base_url or SEARCH_URL
        response = self.client.session.post(
            url,
            headers={"Authorization": f"Bearer {self.config.api_key}",
                     "Content-Type": "application/json"},
            json=body,
            timeout=self.client.timeout,
        )
        if not response.ok:
            raise ProviderError(_error(response))

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"response was not JSON: {response.text[:120]}") from exc

        entries = payload.get("data")
        if entries is None:
            raise ProviderError(
                f"no 'data' key in the response — the schema may have changed "
                f"(keys: {sorted(payload)[:6]})"
            )

        return [self._normalise(entry) for entry in entries][:limit]

    def _normalise(self, entry: dict) -> Job:
        """TheirStack's shape into ours."""
        company = entry.get("company_object") or {}
        job = make_job(
            f"TheirStack",
            entry.get("job_title"),
            company.get("name") or entry.get("company"),
            entry.get("url") or entry.get("final_url") or entry.get("source_url"),
            entry.get("location") or entry.get("short_location"),
            entry.get("description"),
            entry.get("date_posted"),
            entry.get("technology_slugs"),
        )
        job.provider = self.name
        # These arrive structured, so they are worth keeping rather than
        # paying a model to read them back out of the description later.
        if entry.get("remote") is not None:
            job.remote_policy = "Remote" if entry["remote"] else "Unclear"
        if entry.get("salary_string"):
            job.salary = str(entry["salary_string"])[:200]
        if entry.get("seniority"):
            job.seniority = str(entry["seniority"]).title()[:40]
        return job


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v]
    return [str(value)]


def _error(response) -> str:
    try:
        payload = response.json()
        detail = payload.get("detail") or payload.get("message") or str(payload)[:160]
    except ValueError:
        detail = response.text[:160]
    if response.status_code in (401, 403):
        return f"auth rejected ({response.status_code}) — check THEIRSTACK_API_KEY: {detail}"
    if response.status_code == 402:
        return f"credits exhausted at the vendor ({response.status_code}): {detail}"
    if response.status_code == 429:
        return f"rate limited ({response.status_code}): {detail}"
    return f"HTTP {response.status_code}: {detail}"
