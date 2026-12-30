"""Read the public TestDevJobs list without following job or application links."""

from html.parser import HTMLParser
import re

from .discovery import Posting, SourceError


class JobCards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self.card = None
        self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if "job-tile-wrapper" in classes:
            self.card = {}
        if self.card is None:
            return
        if tag == "a" and re.fullmatch(r"/job/[\w-]+/", attrs.get("href") or ""):
            self.card["path"] = attrs["href"]
        if tag == "p":
            self.field = next((f for c, f in (("comptitle", "company"), ("jobtitle", "title")) if c in classes), None)

    def handle_data(self, text):
        if self.field:
            self.card[self.field] = self.card.get(self.field, "") + text

    def handle_endtag(self, tag):
        if tag == "p":
            if self.field == "title":
                path = self.card["path"]
                self.items.append(Posting(title=self.card["title"], company=self.card["company"],
                    external_id=path, source_url="https://testdevjobs.com" + path, location="",
                    workplace="", employment=[], currency="", period=""))
                self.card = None
            self.field = None


def parse_cards(page):
    parser = JobCards()
    parser.feed(page)
    parser.close()
    if not parser.items and not re.search(r">\s*0 Jobs\s*<", page, re.I):
        raise SourceError("TestDevJobs returned no recognizable job list")
    return parser.items
