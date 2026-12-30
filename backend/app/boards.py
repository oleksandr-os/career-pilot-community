"""Read only the public postings API for a configured employer board."""

import re
from time import sleep

import httpx

from .discovery import Board, Posting, SourceError


API = {
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{slug}",
    "gem": "https://api.gem.com/job_board/v0/{slug}/job_posts/",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "lever": "https://api.lever.co/v0/postings/{slug}",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
}


def endpoint(board: Board) -> str:
    return API[board.provider].format(slug=board.slug)


def _posting(board: Board, job: dict) -> Posting:
    date_fields = {"greenhouse": "first_published", "ashby": "publishedAt", "lever": "createdAt",
                   "workable": "published_on", "smartrecruiters": "releasedDate", "gem": "first_published_at"}
    published = job.get(date_fields[board.provider])
    employment = []
    workplace = ""
    salary = {}
    if board.provider in {"greenhouse", "gem"}:
        title, url, native_id = job["title"], job["absolute_url"], job["id"]
        location = job["location"]["name"]
        workplace = job.get("location_type") or ""
        if job.get("employment_type"):
            employment = [job["employment_type"].replace("_", " ")]
    elif board.provider == "workable":
        title, native_id = job["title"], job["shortcode"]
        url = f"https://apply.workable.com/{board.slug}/j/{native_id}/"
        location = ", ".join(job[k] for k in ("city", "state", "country") if job.get(k))
        workplace = job.get("workplace_type") or ("remote" if job.get("telecommuting") is True else "")
        if job.get("employment_type"):
            employment = [job["employment_type"]]
    elif board.provider == "smartrecruiters":
        title, native_id = job["name"], job["id"]
        url = f"https://jobs.smartrecruiters.com/{board.slug}/{native_id}"
        details = job["location"]
        location = details.get("fullLocation") or details.get("country") or ""
        if details.get("hybrid"):
            workplace = "hybrid"
        elif details.get("remote"):
            workplace = "remote"
        if (job.get("typeOfEmployment") or {}).get("label"):
            employment = [job["typeOfEmployment"]["label"]]
    elif board.provider == "lever":
        title, url, native_id = job["text"], job["hostedUrl"], job["id"]
        categories = job.get("categories") or {}
        location = categories.get("location") or ""
        if categories.get("commitment"):
            employment = [categories["commitment"]]
        workplace = job.get("workplaceType") or ""
        salary = job.get("salaryRange") or {}
    else:
        title, url = job["title"], job["jobUrl"]
        native_id = httpx.URL(url).path.rstrip("/").rsplit("/", 1)[-1]
        location = job.get("location") or ""
        workplace = job.get("workplaceType") or ("remote" if job.get("isRemote") is True else "")
        if job.get("employmentType"):
            employment = [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", job["employmentType"])]
    if not workplace and re.search(r"\bremote\b", location, re.I):
        workplace = "remote"
    # A plain country is insufficient to infer remote work on an employer board.
    if workplace.casefold() == "remote":
        region = re.sub(r"^(?:remote\s*[-,:·(]\s*|remote\s+)|\s*[-,:·(]\s*remote\)?$", "", location, flags=re.I)
        location = region.rstrip(") ").strip() or location
    description = job.get("descriptionPlain") or job.get("descriptionHtml") or job.get("description") or job.get("content")
    if board.provider == "lever":
        sections = [f"{part.get('text', '')}\n{part.get('content', '')}" for part in job.get("lists") or []
                    if isinstance(part, dict)]
        description = "\n".join([description or "", *sections])
    posting = Posting(title=title, company=board.company, published_at=published, source_url=url, external_id=native_id,
                      description=description,
                      location=location, workplace=workplace.casefold(), employment=employment,
                      salary_min=salary.get("min"), salary_max=salary.get("max"),
                      period=salary.get("interval") or "", currency=salary.get("currency") or "")
    if posting.source_url.scheme != "https":
        raise ValueError("Invalid public posting URL")
    return posting


def fetch_board(board: Board, client: httpx.Client) -> list[Posting]:
    postings = []
    seen = set()
    params = {"mode": "json", "limit": 100, "skip": 0} if board.provider == "lever" else {}
    if board.provider == "greenhouse":
        params["content"] = "true"
    page_key = None
    if board.provider == "lever":
        page_key = "skip"
    elif board.provider == "smartrecruiters":
        page_key = "offset"
        params = {"limit": 100, "offset": 0}
    for _ in range(50):
        response = client.get(endpoint(board), params=params, timeout=20, follow_redirects=False)
        if response.status_code != 200:
            raise SourceError(f"{board.provider} returned HTTP {response.status_code}", response.status_code)
        try:
            payload = response.json()
            if board.provider in {"lever", "gem"}:
                rows = payload
            elif board.provider == "smartrecruiters":
                rows = payload["content"]
            else:
                rows = payload["jobs"]
            if not isinstance(rows, list):
                raise ValueError
            for row in rows:
                if board.provider == "ashby" and row.get("isListed") is not True:
                    continue
                posting = _posting(board, row)
                if page_key and posting.external_id in seen:
                    raise ValueError("Repeated pagination result")
                seen.add(posting.external_id)
                host = (posting.source_url.host or "").lower()
                if not any(host == root or host.endswith("." + root) for root in ("linkedin.com", "lnkd.in")):
                    postings.append(posting)
            if page_key is None:
                return postings
            if board.provider == "smartrecruiters":
                if params["offset"] + len(rows) >= payload["totalFound"]:
                    return postings
                if not rows:
                    raise ValueError("Incomplete pagination")
            elif len(rows) < params["limit"]:
                return postings
            params[page_key] += len(rows)
        except (ValueError, TypeError, KeyError, AttributeError, httpx.InvalidURL) as exc:
            raise SourceError(f"Invalid {board.provider} postings response") from exc
        sleep(1)
    raise SourceError(f"{board.provider} exceeded the 50-page limit")
