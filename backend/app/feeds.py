"""Read bounded public feeds. Search terms for Haystack are explicitly shareable."""

import re
from xml.etree import ElementTree

import httpx

from .testdevjobs import parse_cards
from .discovery import Posting, SourceError

ENDPOINTS = {
    "TestDevJobs": "https://testdevjobs.com/location/remote-united-states/",
    "Freehire": "https://freehire.me/api/v1/jobs/search?source_type=ats&category=qa&sort=posted_at&limit=100",
    "Remotive": "https://remotive.com/api/remote-jobs?category=software-dev&limit=100",
    "Remote OK": "https://remoteok.com/api",
    "We Work Remotely": "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    "Haystack": "https://haystackapp.io/mcp",
}


def _make(host, url, **fields):
    posting = Posting(source_url=url, employment=[], currency="", period="", **fields)
    if posting.source_url.host != host or posting.source_url.scheme != "https":
        raise ValueError("Unexpected posting URL")
    return posting


def _parse_feed(source, response):
    if source == "We Work Remotely":
        channel = ElementTree.fromstring(response.content).find("channel")
        if channel is None:
            raise ValueError
        for item in channel.findall("item"):
            company, separator, title = (item.findtext("title") or "").partition(": ")
            if not separator:
                continue
            region = item.findtext("region") or ""
            url = item.findtext("link")
            yield _make("weworkremotely.com", url, title=title, company=company, external_id=url,
                        description=item.findtext("description"),
                        location="Anywhere" if region == "Anywhere in the World" else region)
        return
    payload = response.json()
    if source == "Freehire":
        rows = payload["data"]
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            if row.get("source_type") != "ats" or row.get("closed_at"):
                continue
            slug = row["public_slug"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
                raise ValueError
            yield _make("freehire.me", f"https://freehire.me/jobs/{slug}", external_id=slug,
                        title=row["title"], company=row["company"], location=row.get("location") or "",
                        workplace="")
        return
    rows = payload if source == "Remote OK" else payload["jobs"]
    if not isinstance(rows, list):
        raise ValueError
    for row in rows:
        if source == "Remote OK":
            if "legal" in row and "id" not in row:
                continue
            yield _make("remoteok.com", row["url"], external_id=row["id"], title=row["position"],
                        description=row.get("description"),
                        company=row["company"], location=row.get("location") or "")
        else:
            job = _make("remotive.com", row["url"], external_id=row["id"], title=row["title"],
                        description=row.get("description"),
                        company=row["company_name"], location=row.get("candidate_required_location") or "")
            job.employment = [(row.get("job_type") or "").replace("_", " ")]
            yield job


def fetch_feed(source, client, queries):
    endpoint = ENDPOINTS[source]
    try:
        if source != "Haystack":
            response = client.get(endpoint, timeout=20, follow_redirects=False)
            response.raise_for_status()
            if source == "TestDevJobs":
                return parse_cards(response.text)
            return list(_parse_feed(source, response))
        results = {}
        for query in queries:
            response = client.post(endpoint, headers={"Accept": "application/json, text/event-stream"},
                                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "search_jobs", "arguments": {
                                             "query": query, "posted_within_days": 7, "limit": 20}}},
                                   timeout=20, follow_redirects=False)
            response.raise_for_status()
            rows = response.json()["result"]["structuredContent"]["jobs"]
            if not isinstance(rows, list):
                raise ValueError
            for row in rows:
                item = _make("haystackapp.io", row["url"], external_id=row["id"], title=row["title"],
                             company=row["company"], location=row.get("location") or "",
                             workplace=row.get("work_mode") or "")
                if item.source_url.path.rstrip("/") != f"/jobs/{item.external_id}":
                    raise ValueError
                results[item.external_id] = item
        return list(results.values())
    except httpx.HTTPStatusError as exc:
        raise SourceError(f"{source} returned HTTP {exc.response.status_code}", exc.response.status_code) from exc
    except (ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError) as exc:
        raise SourceError(f"Invalid {source} response") from exc
