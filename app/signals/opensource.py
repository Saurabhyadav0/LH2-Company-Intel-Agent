"""Hugging Face and GitHub footprint: does this company publish models, datasets or code?

Published models are the most direct public proof that a company trains its own.
"""
import re

from .. import config, net
from . import fact

HF = re.compile(r"huggingface\.co/([\w-]+)")
GH = re.compile(r"github\.com/([\w-]+)")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _handles(pattern, links, label, name) -> tuple[list[str], bool]:
    """Handles linked from the site count only if they resemble the brand: sites also link to
    other people's repositories."""
    linked = []
    for link in links:
        m = pattern.search(link)
        if m and m.group(1) not in linked:
            h = _norm(m.group(1))
            if h and (h in _norm(label) or _norm(label) in h):
                linked.append(m.group(1))
    if linked:
        return linked[:2], True
    return sorted({label, f"{label}ai", _norm(name)} - {""}), False


def _hf_orgs(handles: list[str], http) -> list[tuple[str, dict]]:
    orgs = []
    for handle in handles:
        r = http.get(f"https://huggingface.co/api/organizations/{handle}/overview")
        if r.status_code not in (400, 401, 404):
            r.raise_for_status()
            orgs.append((handle, r.json()))
    return orgs


def collect(company: dict, links: list[str]):
    label, facts, errors = net.label_of(company["key"]), [], []

    with net.client() as http:
        handles, linked = _handles(HF, links, label, company["name"])
        try:
            orgs = _hf_orgs(handles, http)
            if not linked:  # guessed: take the most active namesake; an empty one says nothing
                orgs = sorted((o for o in orgs if o[1].get("numModels")),
                              key=lambda o: -o[1]["numModels"])[:1]
            for handle, org in orgs:
                url, identity = f"https://huggingface.co/{handle}", "verified" if linked else "name_match"
                facts.append(fact(
                    f"Hugging Face org '{org.get('fullname', handle)}' ({handle}) has published "
                    f"{org.get('numModels', 0)} models and {org.get('numDatasets', 0)} datasets",
                    url, identity))
                if org.get("numModels"):
                    r = http.get("https://huggingface.co/api/models",
                                 params={"author": handle, "sort": "downloads", "limit": 4})
                    r.raise_for_status()
                    facts.append(fact("Most-downloaded models on Hugging Face: " + "; ".join(
                        f"{m['id'].split('/')[-1]} ({m.get('downloads', 0)} downloads)"
                        for m in r.json()), url, identity))
        except (net.httpx.HTTPError, ValueError) as e:
            errors.append(f"Hugging Face: {type(e).__name__}")

        headers = {"Accept": "application/vnd.github+json"}
        if config.GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {config.GITHUB_TOKEN}"
        handles, linked = _handles(GH, links, label, company["name"])
        for handle in handles:
            try:
                r = http.get(f"https://api.github.com/orgs/{handle}", headers=headers)
                if r.status_code == 404:
                    continue
                r.raise_for_status()
                org = r.json()
                if not linked and net.host_of(org.get("blog") or "") != company["key"]:
                    continue  # GitHub is full of namesakes; the org must point back to the site
                url = org["html_url"]
                r = http.get(f"https://api.github.com/orgs/{handle}/repos",
                             params={"sort": "pushed", "per_page": 100}, headers=headers)
                r.raise_for_status()
                top = sorted((x for x in r.json() if not x["fork"]),
                             key=lambda x: -x["stargazers_count"])[:5]
                facts.append(fact(
                    f"GitHub org '{org.get('name') or handle}' has {org.get('public_repos', 0)} public "
                    "repositories" + ("; most starred: " if top else "") + "; ".join(
                        f"{x['name']} ({x['stargazers_count']} stars)"
                        for x in top), url))
            except (net.httpx.HTTPError, ValueError) as e:
                errors.append(f"GitHub: {type(e).__name__}")

    if errors and not facts:
        raise RuntimeError("; ".join(errors))
    return ("ok" if facts else "empty"), facts, {"note": "; ".join(errors)}
