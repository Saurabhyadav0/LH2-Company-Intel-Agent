"""Company website, read with a real browser (Playwright + Chromium).

Most company sites are client-rendered, so a plain GET often returns an empty shell. We render the
home page, then up to two internal pages most likely to say what the company builds. We honour
robots.txt, and if we meet a CAPTCHA or bot wall we record "blocked" and leave.
"""
import re
import urllib.robotparser
from urllib.parse import urldefrag, urljoin

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from .. import net
from . import fact

WALL = re.compile(r"verify you are (a )?human|are you a robot|just a moment\.\.\.|attention required"
                  r"|access denied|unusual traffic|enable javascript and cookies to continue", re.I)
# Sentences worth quoting to the judge: model building, agents, evaluation, data assets, scale.
RELEVANT = re.compile(
    r"\b(train(ed|ing|s)?|fine-?tun\w+|foundation models?|language models?|llms?|open[- ]weights?|"
    r"reinforcement|agents?|agentic|evaluat\w+|benchmarks?|datasets?|annotat\w+|label(l)?ing|"
    r"robot\w*|speech|voice|machine learning|artificial intelligence|ai|patients?|clinical|"
    r"hospitals?|records|claims|transactions|contracts?|legal|codebases?|developers|customers|"
    r"enterprises?|million|billion|raised|series [a-f])\b", re.I)
PAGES = re.compile(r"research|product|platform|technology|solutions|about|company|models|careers", re.I)


def allowed(url: str) -> bool:
    """robots.txt check. A missing or unreachable robots.txt means no stated restriction."""
    try:
        with net.client(timeout=8, follow_redirects=False) as c:
            target = urljoin(url, "/robots.txt")
            for _ in range(4):
                net.assert_public(target)
                r = c.get(target)
                if not r.is_redirect:
                    break
                target = urljoin(target, r.headers.get("location", ""))
        if r.status_code != 200 or "html" in r.headers.get("content-type", ""):
            return True
        rules = urllib.robotparser.RobotFileParser()
        rules.parse(r.text.splitlines())
        return rules.can_fetch("CompanyIntelBot", url)
    except (net.httpx.HTTPError, net.UnsafeURL):
        return True


def _guard(route) -> None:
    """Drop heavy assets, and block any request that resolves inside a private network."""
    request = route.request
    if request.resource_type in ("image", "media", "font"):
        return route.abort()
    if request.is_navigation_request():
        try:
            net.assert_public(request.url)
        except net.UnsafeURL:
            return route.abort()
    elif not request.url.startswith(("https://", "http://", "data:", "blob:")):
        return route.abort()
    elif request.url.startswith("http"):
        host = net.urlparse(request.url).hostname or ""
        if host not in _guard.seen:
            _guard.seen[host] = net.is_public_host(host)
        if not _guard.seen[host]:
            return route.abort()
    return route.continue_()


_guard.seen = {}

EXTRACT = """() => ({
  title: document.title,
  description: (document.querySelector('meta[name="description"],meta[property="og:description"]')
                || {}).content || '',
  headings: [...document.querySelectorAll('h1,h2')].map(e => e.innerText.trim()).filter(Boolean),
  text: document.body ? document.body.innerText : '',
  links: [...document.querySelectorAll('a[href],iframe[src],script[src]')]
          .map(e => e.href || e.src).filter(h => typeof h === 'string')
})"""


def _load(page, url: str) -> dict:
    response = page.goto(url, wait_until="domcontentloaded", timeout=25_000)
    try:
        page.wait_for_load_state("networkidle", timeout=5_000)
    except PlaywrightError:
        pass  # analytics keep many sites busy for ever; the DOM is what we need
    data = page.evaluate(EXTRACT)
    data["url"] = page.url
    data["http"] = response.status if response else 0
    data["wall"] = bool(WALL.search(data["title"])) or (
        len(data["text"]) < 1500 and bool(WALL.search(data["text"])))
    return data


def snippets(text: str, limit: int) -> list[str]:
    """Verbatim lines that carry a relevant term, best first."""
    found, seen = [], set()
    for line in re.split(r"\n+|(?<=[.!?])\s+", text):
        line = " ".join(line.split())
        if 35 <= len(line) <= 400 and line.lower() not in seen and "cookie" not in line.lower():
            seen.add(line.lower())
            hits = len({m.group(0).lower() for m in RELEVANT.finditer(line)})
            if hits:
                found.append((hits, line))
    found.sort(key=lambda x: -x[0])
    return [line for _, line in found[:limit]]


def collect(company: dict):
    url = company["website"]
    url = url if "://" in url else f"https://{url}"
    net.assert_public(url)
    if not allowed(url):
        return "blocked", [], {"links": [], "note": "robots.txt disallows crawling"}

    pages: list[dict] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            context = browser.new_context(user_agent=net.UA, locale="en-US",
                                          service_workers="block", accept_downloads=False)
            context.route("**/*", _guard)
            page = context.new_page()
            home = _load(page, url)
            if home["wall"]:
                return "blocked", [], {"links": [], "note": "bot check on the home page"}
            if home["http"] >= 400:
                raise RuntimeError(f"home page returned HTTP {home['http']}")
            pages.append(home)

            host, extra = net.host_of(home["url"]), []
            for link in home["links"]:
                link = urldefrag(link)[0]
                path = net.urlparse(link).path
                if (net.host_of(link) == host and PAGES.search(path) and path.count("/") <= 2
                        and link not in extra and link.rstrip("/") != home["url"].rstrip("/")):
                    extra.append(link)
            order = ["research", "models", "technology", "platform", "product", "about", "company",
                     "solutions", "careers"]
            extra.sort(key=lambda u: next((i for i, w in enumerate(order) if w in u.lower()), 99))
            for link in extra[:2]:
                try:
                    if allowed(link):
                        sub = _load(page, link)
                        if not sub["wall"] and sub["http"] < 400:
                            pages.append(sub)
                except PlaywrightError:
                    continue  # the home page is enough to go on
        finally:
            browser.close()

    facts, quoted = [], set()
    for n, data in enumerate(pages):
        head = " | ".join(x for x in [data["title"], data["description"]] if x)
        if head:
            facts.append(fact(f"Page title and description: {head}", data["url"]))
        if n == 0 and data["headings"]:
            facts.append(fact("Home page headings: " + " / ".join(data["headings"][:10]), data["url"]))
        for line in snippets(data["text"], 7 if n == 0 else 4):
            if line not in quoted:
                quoted.add(line)
                facts.append(fact(f'Site says: "{line}"', data["url"]))
    links = sorted({link for d in pages for link in d["links"]})
    return ("ok" if facts else "empty"), facts, {"links": links}
