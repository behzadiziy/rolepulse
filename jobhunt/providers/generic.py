"""A provider whose endpoint, auth and field names all come from config.

TheirStack gets hand-written code because it is the one that matters and its
schema is pinned. The other four are here on a config-driven mapper instead,
and that is a deliberate choice rather than laziness: their response shapes
are not verified in this codebase, and a vendor renaming `job_title` to
`title` should cost a line of YAML, not a patch release.

Everything a normaliser needs — where the list of jobs lives in the payload,
and which of their keys feeds each of our fields — is declared in
providers.yaml under `results_path` and `field_map`. A `field_map` entry may
be a dotted path ("company.name") or a list of candidates tried in order.
"""

from ..models import Job, make_job
from .base import Provider, ProviderError

# our field -> the key most of these APIs use for it
DEFAULT_FIELD_MAP = {
    "title": ["job_title", "title", "name", "position"],
    "company": ["company_name", "company", "employer", "organization"],
    "url": ["url", "job_url", "link", "apply_url", "redirect_url"],
    "location": ["location", "job_location", "city", "region"],
    "description": ["description", "job_description", "text", "summary", "snippet"],
    "posted": ["date_posted", "posted_at", "published_at", "created_at", "date"],
    "tags": ["tags", "skills", "technologies", "categories"],
}


class GenericProvider(Provider):
    """Config-driven. Subclasses supply defaults; YAML overrides them."""

    name = "generic"
    default_url = ""
    default_method = "GET"
    default_results_path = ""
    # bearer | header | query | rapidapi
    default_auth = "bearer"
    default_auth_name = "Authorization"

    def fetch(self, allowance: int) -> list:
        if allowance <= 0:
            return []

        options = dict(self.config.options or {})
        limit = min(int(options.pop("limit", allowance) or allowance), allowance)

        url = self.config.base_url or self.default_url
        if not url:
            raise ProviderError(
                "no base_url — set one in providers.yaml; this provider's "
                "endpoint is not hard-coded"
            )

        method = str(options.pop("method", self.default_method)).upper()
        limit_param = str(options.pop("limit_param", "limit"))
        params = {str(k): v for k, v in options.items() if v is not None}
        params[limit_param] = limit

        headers, params = self._auth(params)

        try:
            if method == "POST":
                response = self.client.session.post(
                    url, headers=headers, json=params, timeout=self.client.timeout)
            else:
                response = self.client.session.get(
                    url, headers=headers, params=params, timeout=self.client.timeout)
        except Exception as exc:  # noqa: BLE001 - re-raised as a provider error
            raise ProviderError(f"{type(exc).__name__}: {str(exc)[:160]}") from exc

        if not response.ok:
            raise ProviderError(_error(response))
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"response was not JSON: {response.text[:120]}") from exc

        entries = self._entries(payload)
        return [self._normalise(entry) for entry in entries if isinstance(entry, dict)][:limit]

    # ── internals ────────────────────────────────────────────────────────────

    def _auth(self, params: dict) -> tuple:
        style = str(self.config.options.get("auth", self.default_auth)).lower()
        name = str(self.config.options.get("auth_name", self.default_auth_name))
        key = self.config.api_key
        headers = {"Accept": "application/json"}

        if style == "bearer":
            headers["Authorization"] = f"Bearer {key}"
        elif style == "header":
            headers[name] = key
        elif style == "rapidapi":
            headers["X-RapidAPI-Key"] = key
            host = self.config.options.get("rapidapi_host")
            if host:
                headers["X-RapidAPI-Host"] = str(host)
        elif style == "query":
            params = dict(params)
            params[name] = key
        else:
            raise ProviderError(f"unknown auth style {style!r} in providers.yaml")

        # Auth settings are not query parameters.
        for noise in ("auth", "auth_name", "rapidapi_host"):
            params.pop(noise, None)
        return headers, params

    def _entries(self, payload) -> list:
        path = self.config.options.get("results_path", self.default_results_path)
        node = payload
        for part in str(path or "").split("."):
            if not part:
                continue
            if not isinstance(node, dict):
                raise ProviderError(
                    f"results_path {path!r} does not fit the response "
                    f"(hit a {type(node).__name__})"
                )
            if part not in node:
                raise ProviderError(
                    f"results_path {path!r} not found — the schema may have "
                    f"changed (keys: {sorted(node)[:6]})"
                )
            node = node[part]
        if isinstance(node, dict):
            node = node.get("results") or node.get("data") or []
        if not isinstance(node, list):
            raise ProviderError(
                f"expected a list of jobs, got {type(node).__name__}"
            )
        return node

    def _normalise(self, entry: dict) -> Job:
        mapping = dict(DEFAULT_FIELD_MAP)
        mapping.update(self.config.field_map or {})
        values = {ours: _dig(entry, theirs) for ours, theirs in mapping.items()}

        job = make_job(
            self.name.title(),
            values.get("title"),
            values.get("company"),
            values.get("url"),
            values.get("location"),
            values.get("description"),
            values.get("posted"),
            values.get("tags"),
        )
        job.provider = self.name
        return job


def _dig(entry: dict, keys):
    """First non-empty value among `keys`, each a plain or dotted path."""
    if isinstance(keys, str):
        keys = [keys]
    for key in keys or []:
        node = entry
        for part in str(key).split("."):
            if isinstance(node, dict):
                node = node.get(part)
            else:
                node = None
                break
        if node not in (None, "", [], {}):
            # A dict here means the mapping points at an object, not a value.
            return node.get("name") if isinstance(node, dict) else node
    return ""


def _error(response) -> str:
    try:
        payload = response.json()
        detail = (payload.get("detail") or payload.get("message")
                  or payload.get("error") or str(payload)[:160])
    except ValueError:
        detail = response.text[:160]
    if response.status_code in (401, 403):
        return f"auth rejected ({response.status_code}): {detail}"
    if response.status_code == 429:
        return f"rate limited ({response.status_code}): {detail}"
    if response.status_code == 402:
        return f"payment required ({response.status_code}): {detail}"
    return f"HTTP {response.status_code}: {str(detail)[:160]}"


# ── the four config-driven providers ─────────────────────────────────────────
#
# Each carries the defaults its docs describe. None of these response shapes
# is verified here, which is exactly why they are config-driven: confirm the
# endpoint and field names against the vendor's docs and correct them in
# providers.yaml without touching Python.

class Techmap(GenericProvider):
    name = "techmap"
    default_url = "https://api.jobdatafeeds.com/api/v1/jobs"
    default_auth = "header"
    default_auth_name = "X-API-Key"
    default_results_path = "data"


class JobsPipe(GenericProvider):
    name = "jobspipe"
    default_url = "https://api.jobspipe.dev/v1/jobs"
    default_auth = "bearer"
    default_results_path = "results"


class LoopCv(GenericProvider):
    name = "loopcv"
    default_url = "https://b2b-api.loopcv.com/connect/loop"
    default_auth = "header"
    default_auth_name = "X-API-KEY"
    default_results_path = "jobs"


class FantasticJobs(GenericProvider):
    name = "fantasticjobs"
    default_url = "https://active-jobs-db.p.rapidapi.com/active-ats-7d"
    default_auth = "rapidapi"
    default_results_path = ""
