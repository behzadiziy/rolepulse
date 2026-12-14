"""Optional LLM layer.

Everything here is off unless OPENROUTER_API_KEY is set. With no key the
crawler scores exactly as it always has — the keyword path is not just a
fallback, it is still the default.

Two stages, never one:

    stage 1   the keyword filter, loosened for recall when the LLM is on
    stage 2   only stage-1 survivors are sent to the model

An unfiltered crawl is ~1,800 postings of which ~95% are irrelevant, and
paying a model to read them would be the whole budget spent on noise.
"""

from .enrich import LlmEnricher, LlmRunStatus
from .prompts import PROMPT_VERSION, TASK

__all__ = ["LlmEnricher", "LlmRunStatus", "PROMPT_VERSION", "TASK"]
