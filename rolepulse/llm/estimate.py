"""Dry-run cost estimate: what one crawl would cost before any key is set.

Builds the real prompts for the real jobs that survived stage one, measures
them, and prices them against OpenRouter's live rate card. Sends nothing.

The token figure is a character-count estimate, not a tokenizer's answer —
see CHARS_PER_TOKEN. It is good to roughly +/-15%, which is enough to decide
whether something costs cents or dollars.
"""

from dataclasses import dataclass, field

from .client import estimate_tokens, fetch_pricing
from .enrich import _chunks
from .prompts import build_messages

# What one posting's reply costs in output tokens: the JSON row is about 60
# tokens, and this leaves room for a long real_location or salary string.
OUTPUT_TOKENS_PER_JOB = 90


@dataclass
class Estimate:
    model: str = ""
    jobs: int = 0
    batches: int = 0
    batch_size: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_price: float = 0.0        # $ per token
    completion_price: float = 0.0
    cached: int = 0
    context_length: int = 0
    largest_batch_tokens: int = 0
    notes: list = field(default_factory=list)

    @property
    def input_cost(self) -> float:
        return self.prompt_tokens * self.prompt_price

    @property
    def output_cost(self) -> float:
        return self.completion_tokens * self.completion_price

    @property
    def total_cost(self) -> float:
        return self.input_cost + self.output_cost

    @property
    def cost_per_job(self) -> float:
        return self.total_cost / self.jobs if self.jobs else 0.0


def estimate_batches(jobs: list, model: str, batch_size: int, http) -> Estimate:
    """Price the jobs that would actually be sent."""
    pricing = fetch_pricing(http, model)
    estimate = Estimate(
        model=model,
        jobs=len(jobs),
        batch_size=batch_size,
        prompt_price=pricing["prompt"],
        completion_price=pricing["completion"],
        context_length=pricing.get("context_length") or 0,
    )

    for batch in _chunks(jobs, batch_size):
        estimate.batches += 1
        # The real prompt, not a guess at one.
        text = "".join(message["content"] for message in build_messages(batch))
        tokens = estimate_tokens(text)
        estimate.prompt_tokens += tokens
        estimate.completion_tokens += OUTPUT_TOKENS_PER_JOB * len(batch)
        estimate.largest_batch_tokens = max(estimate.largest_batch_tokens, tokens)

    if estimate.context_length and estimate.largest_batch_tokens > estimate.context_length:
        estimate.notes.append(
            f"largest batch is ~{estimate.largest_batch_tokens:,} tokens but the "
            f"model's context is {estimate.context_length:,} — lower the batch size"
        )
    return estimate


def format_estimate(estimate: Estimate, label: str = "") -> str:
    lines = []
    if label:
        lines.append(label)
    lines += [
        f"  model               {estimate.model}",
        f"  jobs to send        {estimate.jobs:,}"
        + (f"  ({estimate.cached:,} already cached, not re-sent)" if estimate.cached else ""),
        f"  batches             {estimate.batches:,} of up to {estimate.batch_size}",
        f"  input tokens  (est) {estimate.prompt_tokens:,}",
        f"  output tokens (est) {estimate.completion_tokens:,}",
        f"  largest batch       ~{estimate.largest_batch_tokens:,} tokens"
        + (f" (context {estimate.context_length:,})" if estimate.context_length else ""),
        f"  input cost          ${estimate.input_cost:.4f}"
        f"   (${estimate.prompt_price * 1e6:.4f}/M tokens)",
        f"  output cost         ${estimate.output_cost:.4f}"
        f"   (${estimate.completion_price * 1e6:.4f}/M tokens)",
        f"  ESTIMATED TOTAL     ${estimate.total_cost:.4f}"
        f"   (${estimate.cost_per_job:.5f}/job)",
    ]
    for note in estimate.notes:
        lines.append(f"  NOTE: {note}")
    return "\n".join(lines)
