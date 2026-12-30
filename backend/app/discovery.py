"""Read the public Jobicy engineering feed and assess postings locally."""

import re
from html import unescape
from time import sleep
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, field_validator, model_validator

from .jobs import JobInput
from .experience_match import description_text

ENDPOINT = "https://jobicy.com/api/jobs"

def jobicy_url(industry):
    params = {"count": "100"}
    if industry:
        params["industry"] = industry
    return httpx.URL(ENDPOINT, params=params)


RULE_VERSION = "preferences-v4+experience-v1"
# Unambiguous alternatives in compound Jobicy labels. An unknown qualifier could be a city or state.
BROAD_REGIONS = frozenset({
    "usa", "united states", "canada", "mexico", "latam", "europe", "uk", "united kingdom",
    "australia", "new zealand", "emea", "apac", "anywhere", "worldwide",
})

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Board(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider: Literal["greenhouse", "lever", "ashby", "workable", "gem", "smartrecruiters"]
    slug: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")]
    company: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    public_feeds: list[Literal["TestDevJobs", "Freehire", "Remotive", "Remote OK", "We Work Remotely"]] = Field(
        default_factory=lambda: ["Freehire", "TestDevJobs"])
    haystack_queries: list[Term] = Field(default_factory=list, max_length=5)
    boards: list[Board] = Field(default_factory=list, max_length=100)
    roles: list[Term] = Field(min_length=1)
    remote_regions: list[Term]
    jobicy_industry: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+$")] | None = "engineering"
    hybrid_locations: list[Term]
    preferred_employment: list[Term] = Field(min_length=1)
    annual_usd_min: PositiveInt | None = None
    annual_usd_max: PositiveInt | None = None

    @model_validator(mode="after")
    def check_range(self):
        if not (self.remote_regions or self.hybrid_locations):
            raise ValueError("Supply at least one remote region or hybrid city")
        if self.annual_usd_min and self.annual_usd_max and self.annual_usd_min > self.annual_usd_max:
            raise ValueError("Annual salary minimum exceeds maximum")
        if len(set(self.public_feeds)) != len(self.public_feeds):
            raise ValueError("Each feed may be configured only once")
        if len({(b.provider, b.slug.casefold()) for b in self.boards}) != len(self.boards):
            raise ValueError("Each employer board may be configured only once")
        return self


class Posting(JobInput):
    description: str = Field(default="", exclude=True, repr=False)
    external_id: PositiveInt | Term
    workplace: str = "remote"
    published_at: str | int | None = None
    location: str
    employment: list[str]
    salary_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    salary_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    currency: str
    period: str

    @field_validator("description", mode="before")
    @classmethod
    def readable_description(cls, value):
        return description_text(value)


class JobicyPosting(Posting):
    external_id: PositiveInt


class SourceError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def fetch_jobicy(client: httpx.Client, industry: str | None = "engineering") -> list[Posting]:
    postings = []
    params = dict(jobicy_url(industry).params)
    seen_cursors = set()
    while True:
        response = client.get(ENDPOINT, params=params, timeout=20)
        if response.status_code != 200:
            raise SourceError(f"Jobicy returned HTTP {response.status_code}", response.status_code)
        try:
            data = response.json()
            if data.get("success") is False or not isinstance(data["jobs"], list):
                raise ValueError
            for job in data["jobs"]:
                posting = JobicyPosting(
                    title=unescape(job["jobTitle"]), company=unescape(job["companyName"]),
                    source_url=job["url"], external_id=job["id"],
                    description=job.get("jobDescription"),
                    location=job.get("jobGeo") or "", employment=job.get("jobType") or [],
                    salary_min=job.get("salaryMin") or None, salary_max=job.get("salaryMax") or None,
                    currency=job.get("salaryCurrency") or "", period=job.get("salaryPeriod") or "",
                )
                if posting.source_url.scheme != "https" or posting.source_url.host != "jobicy.com":
                    raise ValueError
                postings.append(posting)
            cursor = data.get("nextCursor")
            if not cursor and not data.get("hasMore"):
                return postings
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                raise ValueError
            seen_cursors.add(cursor)
            params["cursor"] = cursor
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise SourceError("Invalid Jobicy response") from exc
        sleep(1)


def words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def assess(posting: Posting, prefs: Preferences) -> dict:
    title = words(posting.title)
    role = next((term for term in prefs.roles if words(term) and words(term) <= title), None)
    score = 45 if role else 0
    reasons = [f"Role matches {role} (+45)." if role else "No preferred role matched (+0)."]

    hybrid = posting.workplace == "hybrid" or "hybrid" in title or "hybrid" in words(posting.location)
    regions = prefs.hybrid_locations if hybrid else prefs.remote_regions
    # Compare whole geographic labels. Qualified or ambiguous regions need manual review.
    label = " ".join(posting.location.casefold().split())
    allowed = {" ".join(region.casefold().split()) for region in regions}
    alternatives = {part.strip() for part in label.split(",")}
    eligible = label in allowed or (bool(alternatives & allowed) and alternatives <= BROAD_REGIONS | allowed)
    if hybrid:
        eligible = any(words(region) and words(region) <= (words(posting.location) | title) for region in regions)
    onsite = bool(re.search(r"\bon[ -]?site\b", posting.title + " " + posting.location, re.I))
    if (onsite or posting.workplace != "remote") and not hybrid:
        eligible = False
    score += 25 if eligible else 0
    reasons.append(f"Location {posting.location or 'unspecified'}: "
                   + ("matches preference (+25)." if eligible else "eligibility unconfirmed (+0)."))

    comparable = (posting.currency.upper() == "USD" and posting.period.casefold() in
                  {"year", "yearly", "annual", "annually", "per year", "yr"})
    low, high = posting.salary_min, posting.salary_max
    consistent = low is None or high is None or low <= high
    below = comparable and consistent and high is not None and prefs.annual_usd_min is not None and high < prefs.annual_usd_min
    overlaps = False
    if prefs.annual_usd_min is None and prefs.annual_usd_max is None:
        pay = "No salary preference configured (+0)."
    elif comparable and low is not None and high is not None and low <= high:
        if (prefs.annual_usd_max is None or low <= prefs.annual_usd_max) and not below:
            overlaps = True
            score += 20
            pay = "Published annual USD range overlaps the target (+20)."
        else:
            pay = "Published annual USD range falls outside the target (+0)."
    elif below:
        pay = "Published annual USD ceiling falls below the target (+0)."
    else:
        pay = "Annual USD range unconfirmed (+0)."
    reasons.append(pay)
    preferred = any(words(term) == words(kind) for term in prefs.preferred_employment for kind in posting.employment)
    score += 10 if preferred else 0
    reasons.append("Preferred employment type (+10)." if preferred else "Review employment terms (+0).")
    relevant = bool(role and eligible and not below)
    follow_up = None
    if relevant:
        follow_up = "Review the original posting"
        if not overlaps and (prefs.annual_usd_min or prefs.annual_usd_max):
            follow_up += " and verify compensation"
        if not preferred:
            follow_up += " and evaluate employment terms"
        if hybrid:
            follow_up += " and verify commuting distance"
        follow_up += "."
    return {"score": score, "relevant": relevant, "reasons": reasons, "follow_up": follow_up}
