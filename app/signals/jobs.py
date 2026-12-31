"""Open roles from the public job-board APIs of Greenhouse, Lever and Ashby.

Hiring shows where money is going. The board is taken from a link on the company's site; failing
that we try the brand name as the board id and mark the result as a name match only.
"""
import re

from .. import net
from . import fact

BOARDS = {
    "greenhouse": (re.compile(r"greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([\w-]+)"),
                   "https://boards-api.greenhouse.io/v1/boards/{}/jobs"),
    "lever": (re.compile(r"jobs\.(?:eu\.)?lever\.co/([\w.-]+)"),
              "https://api.lever.co/v0/postings/{}?mode=json"),
    "ashby": (re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)"),
              "https://api.ashbyhq.com/posting-api/job-board/{}"),
}
MODEL = re.compile(r"machine learning|\bml\b|research (scientist|engineer)|\bllm|deep learning|"
                   r"applied (ai|scientist)|\bai (engineer|researcher)|computer vision|\bnlp\b|"
                   r"reinforcement|pre-?training|post-?training|\brl\b", re.I)
DATA = re.compile(r"annotat|label(l)?ing|human data|data (quality|operations|acquisition|partner|"
                  r"collection)|\bevals?\b|evaluation|ai train(er|ing)|rlhf|red team", re.I)


def _titles(board: str, slug: str, http) -> list[str] | None:
    r = http.get(BOARDS[board][1].format(slug))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    if isinstance(data, list):
        return [j.get("text", "") for j in data]
    return [j.get("title", "") for j in data.get("jobs", [])]


def collect(company: dict, links: list[str]):
    found = []
    for board, (pattern, _) in BOARDS.items():
        for link in links:
            m = pattern.search(link)
            if m and m.group(1) not in ("embed", "v1") and (board, m.group(1)) not in found:
                found.append((board, m.group(1)))
    identity = "verified" if found else "name_match"
    names = {net.label_of(company["key"]), re.sub(r"\W", "", company["name"].lower())}
    candidates = found[:3] or [(b, s) for s in sorted(names - {""}) for b in BOARDS]

    with net.client() as http:
        for board, slug in candidates:
            titles = _titles(board, slug, http)
            if not titles:
                continue
            url = BOARDS[board][1].format(slug)
            facts = [fact(f"{len(titles)} open roles on its {board.title()} job board", url, identity)]
            for label, pattern in (("machine-learning or AI research", MODEL),
                                   ("data collection, labelling or evaluation", DATA)):
                hits = sorted({t.strip() for t in titles if pattern.search(t)})
                facts.append(fact(
                    f"{len(hits)} distinct open role titles in {label}"
                    + (": " + "; ".join(hits[:7]) if hits else ""), url, identity))
            return "ok", facts, {}
    return "empty", [], {}
