"""Tests for relative date parsing and strict location/language/employment filters."""

import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rolepulse.common.dates import parse_date, parse_relative  # noqa: E402
from rolepulse.domain import filters  # noqa: E402
from rolepulse.domain.filters import (  # noqa: E402
    check_employment,
    check_language,
    check_location,
    exclusion_reasons,
)
from rolepulse.models import Job, make_job  # noqa: E402

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


def build_job(**kwargs) -> Job:
    defaults = dict(
        source="RemoteYeah",
        title="Remote DevOps Engineer",
        company="Acme",
        url="https://remoteyeah.com/jobs/remote-devops-engineer-acme",
        location="United States",
        description="We build things. You will automate kubernetes infrastructure.",
        tags=["AWS", "Terraform", "DevOps"],
        raw_locations=["United States"],
        location_type="TELECOMMUTE",
        employment_types=["FULL_TIME"],
    )
    defaults.update(kwargs)
    return make_job(
        defaults["source"],
        defaults["title"],
        defaults["company"],
        defaults["url"],
        location=defaults["location"],
        description=defaults["description"],
        posted=defaults.get("posted", ""),
        tags=defaults["tags"],
        raw_locations=defaults["raw_locations"],
        location_type=defaults["location_type"],
        employment_types=defaults["employment_types"],
    )


# ── relative dates ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Posted 1 month ago", date(2026, 10, 20)),
        ("3 weeks ago", date(2026, 10, 29)),
        ("Posted 7 hours ago", date(2026, 11, 19)),
        ("Posted 2 days ago", date(2026, 11, 17)),
        ("Posted a year ago", date(2025, 11, 19)),
        ("Posted an hour ago", date(2026, 11, 19)),
        ("Posted yesterday", date(2026, 11, 18)),
        ("Posted just now", date(2026, 11, 19)),
        ("Recent", None),
        ("sometime last week", None),
        ("", None),
    ],
)
def test_parse_relative(text, expected):
    parsed = parse_relative(text, NOW)
    assert (parsed.date() if parsed else None) == expected


def test_parse_date_falls_back_to_relative_strings():
    assert parse_date("3 days ago") is not None
    assert parse_date("yesterday") is not None
    assert parse_date("sometime last week") is None


# ── 1. location & work-mode ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "locations",
    [
        ["United States"],
        ["Worldwide"],
        ["Anywhere"],
        ["Canada", "United States"],
        ["North America", "Canada", "United States"],
    ],
)
def test_location_allowed(locations):
    assert check_location(build_job(raw_locations=locations)) is None


@pytest.mark.parametrize(
    "locations",
    [
        ["Latin America", "Mexico"],
        ["Canada"],
        ["Europe"],
        ["United Kingdom"],
        ["Brazil", "Colombia"],
        ["Philippines"],
    ],
)
def test_location_other_regions_excluded(locations):
    reason = check_location(build_job(raw_locations=locations))
    assert reason is not None and reason.startswith("Location restricted to")


def test_location_missing_or_not_remote():
    assert check_location(build_job(raw_locations=[])) == "Location requirement not stated"
    # Non-RemoteYeah sources don't populate raw_locations and should not be dropped for that alone.
    assert check_location(build_job(source="RemoteOK", raw_locations=[])) is None
    reason = check_location(build_job(location_type="ONSITE"))
    assert reason is not None and "Not remote" in reason


@pytest.mark.parametrize(
    "title",
    [
        "Remote DevOps Engineer - Remote, Latin America",
        "Remote Senior DevOps Engineer - LATAM",
        "Remote Devops Engineer (UK)",
        "Remote Staff DevOps Engineer - Europe",
        "Remote Senior Backend PHP Developer - Onsite or remote within the EU",
        "Remote Staff Python Engineer (Full remote France)",
    ],
)
def test_location_title_region_excluded_even_if_marked_worldwide(title):
    assert check_location(build_job(title=title, raw_locations=["Worldwide"])) is not None


def test_location_title_us_or_canada_kept():
    assert check_location(build_job(title="Remote DevOps Engineer (US or Canada)")) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Flexible hybrid work model and outstanding work-life balance.",
        "20 days of annual leave and hybrid working mode.",
        "Enhance platform reliability in a hybrid work environment.",
        "This is a hybrid role based in Austin.",
        "Flexible hybrid work arrangements and generous PTO.",
        "You must work on-site at our Chicago office.",
        "This is an in-office position.",
        "Expect 3 days per week in the office.",
        "Relocation is required.",
    ],
)
def test_location_hybrid_and_onsite_excluded(sentence):
    assert check_location(build_job(description=sentence)) is not None


@pytest.mark.parametrize(
    "sentence",
    [
        "Flexible work options: hybrid (2 days/week in office) or fully remote.",
        "Flexible work options: hybrid in Denver or fully remote.",
        "The position allows for a remote/hybrid work environment.",
        "Remote/hybrid work environment and flexible PTO.",
        "Experience with hybrid cloud environments (AWS + on-prem).",
        "Build hybrid mobile apps with Ionic.",
        "Occasional on-site visits to customers may be needed.",
        "Must be authorized to work in the United States.",
        "The salary range for candidates in California, New York and Washington is $150k-$180k.",
        "Employees in Colorado are eligible for our 401k plan.",
        "We are unable to hire in Alaska or Hawaii.",
        "Candidates must reside in Illinois, Indiana or Wisconsin.",
    ],
)
def test_location_text_kept(sentence):
    assert check_location(build_job(description=sentence)) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Candidates must reside in Texas, Florida or Georgia.",
        "We are currently hiring in the following states: California, Oregon, Washington.",
        "We cannot hire employees located in Illinois or New York.",
        "Open to candidates in all US states except Illinois and California.",
    ],
)
def test_location_state_restrictions_without_illinois_excluded(sentence):
    assert check_location(build_job(description=sentence)) is not None


def test_region_any_skips_us_and_illinois_restrictions():
    job = build_job(
        title="Remote DevOps Engineer (UK)",
        raw_locations=["United Kingdom"],
        description="Candidates must reside in Texas. Kubernetes.",
    )
    assert check_location(job, region="us") is not None
    assert check_location(job, region="any") is None
    # Hybrid/onsite still applies even with region="any".
    assert check_location(build_job(description="This is an in-office position."), region="any") is not None


# ── 2. language ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "description, title",
    [
        ("Fluent or native Russian and confident working level English.", "Remote AI-first Full Stack Developer"),
        ("Fluency in Mandarin is required.", "Remote Backend Engineer"),
        ("Spanish and English fluency required.", "Remote Engineer"),
        ("You speak Portuguese at C1 level.", "Remote Engineer"),
        ("Business-level Japanese.", "Remote Engineer"),
        ("We build things.", "Remote Senior PhP Developer - German speaking (REF5020N)"),
    ],
)
def test_language_required_excluded(description, title):
    reason = check_language(build_job(description=description, title=title))
    assert reason is not None and reason.startswith("Requires")


@pytest.mark.parametrize(
    "description",
    [
        "Fluent English is required.",
        "Spanish is a plus.",
        "Bilingual (English/Spanish) is nice to have.",
        "Knowledge of German would be an advantage.",
        "Polish the UI and make sure the experience feels fluent.",
        "Experience supporting Spanish-speaking markets.",
        "Strong written and verbal communication skills.",
    ],
)
def test_language_kept(description):
    assert check_language(build_job(description=description)) is None


def test_language_description_written_in_french():
    french = (
        "Nous recherchons un développeur pour rejoindre notre équipe. Vous serez responsable de la "
        "maintenance des sites et de la mise en place des nouvelles fonctionnalités avec les équipes. "
        "Vous travaillerez avec le chef de projet et les designers pour livrer des sites de qualité. "
        "Nous offrons un environnement de travail flexible et une équipe dynamique pour vous accompagner "
        "dans votre carrière et dans le développement de vos compétences au sein de la société."
    )
    assert check_language(build_job(description=french)) == "Description written in French"


# ── 3. employment type ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sentence",
    [
        "Compensation of $80 - $120 per hour with W-2 employment.",
        "This is a W2 position.",
        "W2 only, no C2C.",
        "This is a direct hire opportunity.",
        "Permanent hire after onboarding.",
        "This is a permanent position.",
        "You will join as a full-time employee.",
        "Employment type: Employee",
    ],
)
def test_employment_excluded(sentence):
    assert check_employment(build_job(description=sentence)) is not None


@pytest.mark.parametrize(
    "sentence",
    [
        "Full-time, 40 hours per week.",
        "Work in a flexible and inclusive culture with a focus on employee well-being.",
        "Generous employee benefits and stock options.",
        "Potential for permanent role as technology organization expands.",
        "Contract-to-hire; permanent position possible after 6 months.",
        "Open to W2 or 1099 / C2C.",
        "Our employees love working here.",
        "",
    ],
)
def test_employment_kept(sentence):
    assert check_employment(build_job(description=sentence)) is None


def test_employment_type_from_structured_data():
    assert check_employment(build_job(employment_types=["FULL_TIME"])) is None
    assert check_employment(build_job(employment_types=["CONTRACTOR"])) is None
    assert check_employment(build_job(employment_types=[])) is None
    assert check_employment(build_job(employment_types=["PERMANENT"])) is not None


# ── end-to-end strict toggle ─────────────────────────────────────────────────


def test_passes_respects_strict_flag():
    w2_job = build_job(
        description="Remote DevOps Engineer with kubernetes. This is a W2 position.",
    )
    assert not filters.passes(w2_job, region="us", strict=True)
    assert filters.passes(w2_job, region="us", strict=False)
    assert any("W2" in r for r in exclusion_reasons(w2_job, region="us", strict=True))
    assert exclusion_reasons(w2_job, region="us", strict=False) == []
