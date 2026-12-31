"""Recent headlines from the Google News RSS feed: funding, launches, partnerships.

Matched on company name only (case-sensitive, so "how to scale AI" is not Scale AI), so these facts
are always marked name_match.
"""
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from .. import net
from . import fact

SIGNIFICANT = re.compile(r"rais|fund|series [a-f]|valu|acqui|launch|partner|model|agent|\bai\b|data|"
                         r"licens|revenue|ipo|layoff|lawsuit", re.I)
MAX_AGE_DAYS = 365


def _distinct(items: list, name: str, limit: int) -> list:
    """Skip headlines that retell a story already picked, so one event cannot fill every slot."""
    own, picked = set(re.findall(r"\w+", name.lower())), []
    for item in items:
        words = {w[:6] for w in re.findall(r"\w{6,}", item[2].rsplit(" - ", 1)[0].lower())
                 if w not in own}
        if all(not words & other for _, other in picked):
            picked.append((item, words))
        if len(picked) == limit:
            break
    return [item for item, _ in picked]


def collect(company: dict):
    name = company["name"]
    with net.client() as http:
        r = http.get("https://news.google.com/rss/search",
                     params={"q": f'"{name}"', "hl": "en-US", "gl": "US", "ceid": "US:en"})
        r.raise_for_status()
    items, seen = [], set()
    for item in ET.fromstring(r.content).iter("item"):
        title = item.findtext("title") or ""
        try:
            when = parsedate_to_datetime(item.findtext("pubDate") or "")
        except ValueError:
            continue
        headline = title.rsplit(" - ", 1)[0]
        if (not re.search(rf"(?<![\w-]){re.escape(name)}\b", headline) or headline.lower() in seen
                or time.time() - when.timestamp() > MAX_AGE_DAYS * 86400):
            continue
        seen.add(headline.lower())
        items.append((bool(SIGNIFICANT.search(headline)), when, title, item.findtext("link") or ""))
    items.sort(key=lambda x: (x[0], x[1]), reverse=True)
    facts = [fact(f'Headline {when:%Y-%m-%d}: "{title}"', link, "name_match")
             for _, when, title, link in _distinct(items, name, 7)]
    return ("ok" if facts else "empty"), facts, {}
