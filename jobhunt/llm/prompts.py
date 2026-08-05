"""The prompt, its version, and the shape of the reply.

PROMPT_VERSION is part of every cache key. Bump it whenever the wording or
the requested fields change: the same job asked the same question must always
come back with the same answer, and a changed question is a different
question. Nothing here reads the network.

Classification and extraction share one request on purpose. They need the same
input — the description, which is nearly all of the token cost — so asking
twice would roughly double the bill for the same reading.
"""

# Cache and spend rows are keyed by the task too, so each one can be versioned
# and invalidated on its own — changing the fit prompt must not throw away
# every classification ever paid for.
TASK = "classify_extract"
TASK_FIT = "cv_fit"
TASK_COVER = "cover_note"

PROMPT_VERSIONS = {
    TASK: 1,
    TASK_FIT: 1,
    TASK_COVER: 1,
}

# The classify task's version, kept as a module constant because it is what
# the cache rows written before the other tasks existed were keyed on.
PROMPT_VERSION = PROMPT_VERSIONS[TASK]


def prompt_version(task: str) -> int:
    return PROMPT_VERSIONS.get(task, 1)

TRACKS = ("Magento 2", "PHP / Laravel", "AI Automation", "DevOps")
NONE_TRACK = "None"

REMOTE_POLICIES = ("Remote", "Hybrid", "On-site", "Unclear")
SENIORITIES = ("Junior", "Mid", "Senior", "Lead", "Principal", "Not stated")
NOT_STATED = "Not stated"

# Long enough to reach the fine print. The country restriction this exists to
# find is usually in a "Requirements" block near the end, so trimming the
# description to a snippet defeats the most valuable field in the schema.
DESCRIPTION_LIMIT = 3000

SYSTEM = (
    "You classify software job postings and extract facts from them. "
    "You reply with a single JSON object and nothing else — no prose, no "
    "markdown fences. You never guess: when a posting does not state "
    "something, you say so."
)

_INSTRUCTIONS = """\
For each numbered posting below, do two things.

1. CLASSIFY it into exactly one of these tracks:
   - "Magento 2"      Magento / Adobe Commerce / Mage-OS / Hyvä work
   - "PHP / Laravel"  general PHP, Laravel or Symfony backend work
   - "AI Automation"  building with LLMs, RAG, agents, or workflow automation
   - "DevOps"         infrastructure, Kubernetes, CI/CD, SRE, platform work
   - "None"           anything else, including non-engineering roles

   Judge the ACTUAL ROLE, not passing mentions. A company that merely says it
   "uses AI" is not an AI role; a stack list naming Kubernetes does not make a
   frontend job a DevOps job. Give a confidence between 0 and 1.

2. EXTRACT these fields, using only what the posting says:

   real_location   The geographic constraint on the CANDIDATE, found anywhere
                   in the text. This matters more than any other field: most
                   postings are headed "Remote" and then restrict hiring to
                   one country deep in the body. Read the whole posting and
                   report the real constraint — "US only", "Canada or US",
                   "EU, CET +/- 2", "Germany", "Worldwide". Prefer the
                   narrowest constraint stated. Use "Not stated" only when the
                   posting genuinely never limits where the candidate may be.
   remote_policy   One of "Remote", "Hybrid", "On-site", "Unclear".
   salary          Pay as stated, with currency and period, e.g.
                   "$120,000-$150,000/yr" or "EUR 65k/yr". Never estimate a
                   number that is not written down. "Not stated" otherwise.
   seniority       One of "Junior", "Mid", "Senior", "Lead", "Principal",
                   "Not stated".
   visa            What the posting says about sponsorship or work
                   authorization, e.g. "No sponsorship", "H-1B sponsored",
                   "Must have EU work permit". "Not stated" otherwise.

"Not stated" is a correct and expected answer. Inventing a plausible value is
the one thing you must not do.

Reply with exactly this JSON object, one entry per posting, keeping the
numeric ids you were given:

{"results": [{"id": 1, "track": "DevOps", "confidence": 0.9,
  "real_location": "US only", "remote_policy": "Remote",
  "salary": "Not stated", "seniority": "Senior", "visa": "No sponsorship"}]}
"""

RESULT_FIELDS = ("track", "confidence", "real_location", "remote_policy",
                 "salary", "seniority", "visa")

# Sent as a second turn when the first reply would not parse.
RETRY_NUDGE = (
    "That was not valid JSON. Reply again with ONLY the JSON object described "
    "above — one entry per posting, no markdown fences, no commentary."
)


def render_job(index: int, job) -> str:
    """One posting as the model sees it."""
    description = (job.description or "")[:DESCRIPTION_LIMIT]
    return (
        f"--- POSTING {index} ---\n"
        f"Title: {job.title}\n"
        f"Company: {job.company}\n"
        f"Location field: {job.location or '(empty)'}\n"
        f"Description: {description}\n"
    )


def build_messages(jobs: list) -> list:
    """The full chat payload for one batch."""
    postings = "\n".join(render_job(i, job) for i, job in enumerate(jobs, start=1))
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"{_INSTRUCTIONS}\n\n{postings}"},
    ]


# ── CV fit scoring ───────────────────────────────────────────────────────────

FIT_SYSTEM = (
    "You assess how well one specific candidate fits a job posting, using "
    "only their CV and the posting. You reply with a single JSON object and "
    "nothing else. You are blunt: most candidates are a mediocre fit for most "
    "postings, and saying so is more useful than flattery."
)

FIT_RESULT_FIELDS = ("fit_score", "fit_verdict", "cv_gaps")

# Anchored rather than left to taste: an unanchored 0-100 scale is what makes
# a model put everything between 65 and 75.
_FIT_INSTRUCTIONS = """\
Below is the candidate's CV, then a set of numbered job postings.

For each posting, score the fit from 0 to 100 and use the whole range. The
bands are:

  90-100  Would be shortlisted. Has the core technology, the seniority and
          the domain the posting asks for.
  70-89   Strong. Core technology and seniority match; a secondary
          requirement is missing or thin.
  50-69   Plausible. Transferable, but missing something the posting calls
          for explicitly.
  30-49   Weak. Would need to be taught the main technology of the role.
  0-29    Wrong role, wrong stack, or wrong seniority.

Score against what the POSTING asks for, not against how good the CV is in
general. A brilliant PHP CV is a poor fit for a Rust role and should score
under 30. Do not cluster your answers: if a batch genuinely contains one good
fit and nine bad ones, that is what you should return.

Also give:

  fit_verdict  ONE line, under 140 characters, saying why that score. Name
               the specific thing that decided it. Not "good match for this
               role" — say "8 years Magento 2 against their Adobe Commerce
               requirement, but no AWS".
  cv_gaps      Up to 4 very short items, each naming something the posting
               requires that the CV does not evidence. Use [] when the CV
               covers everything asked for. Each item under 60 characters.

Reply with exactly this JSON object, keeping the numeric ids you were given:

{"results": [{"id": 1, "fit_score": 72,
  "fit_verdict": "8 years Magento 2 matches their Adobe Commerce stack; no Kubernetes experience shown",
  "cv_gaps": ["Kubernetes", "AWS at scale"]}]}
"""

# The CV is sent once per batch, not once per job, which is most of why
# batching pays for itself on this task.
CV_LIMIT = 12000


def build_fit_messages(jobs: list, cv_text: str) -> list:
    postings = "\n".join(render_job(i, job) for i, job in enumerate(jobs, start=1))
    cv = (cv_text or "")[:CV_LIMIT]
    return [
        {"role": "system", "content": FIT_SYSTEM},
        {"role": "user", "content": (
            f"{_FIT_INSTRUCTIONS}\n\n--- CANDIDATE CV ---\n{cv}\n\n{postings}"
        )},
    ]


# ── cover notes ──────────────────────────────────────────────────────────────

COVER_SYSTEM = (
    "You draft the opening of a job application in the candidate's own "
    "voice: plain, specific, no throat-clearing. You reply with a single "
    "JSON object and nothing else."
)

_COVER_INSTRUCTIONS = """\
Write exactly three sentences for this application, in this order:

  1. What in the CV matches THIS role — name the specific technology or
     responsibility the posting asks for.
  2. One concrete number from the CV: years, scale, throughput, team size,
     revenue, migration size. It must be a number that actually appears in
     the CV. If the CV contains no usable number, say so in the
     "missing_number" field and write the sentence without inventing one.
  3. Why this company specifically, grounded in something the posting says.
     If the posting gives you nothing to work with, say that in
     "missing_company_hook" rather than inventing a reason to admire them.

No greeting, no sign-off, no "I am excited to". Do not invent anything that
is not in the CV or the posting.

Reply with exactly:

{"cover_note": "<the three sentences>", "missing_number": false,
 "missing_company_hook": false}
"""


def build_cover_messages(job, cv_text: str) -> list:
    cv = (cv_text or "")[:CV_LIMIT]
    return [
        {"role": "system", "content": COVER_SYSTEM},
        {"role": "user", "content": (
            f"{_COVER_INSTRUCTIONS}\n\n--- CANDIDATE CV ---\n{cv}\n\n"
            f"{render_job(1, job)}"
        )},
    ]
