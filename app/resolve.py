"""Find a company's website when the sheet has only its name, via Wikidata's official-website field."""
from . import net

API = "https://www.wikidata.org/w/api.php"


def find_website(name: str) -> str | None:
    with net.client() as http:
        r = http.get(API, params=dict(action="wbsearchentities", search=name, language="en",
                                      type="item", limit=5, format="json"))
        r.raise_for_status()
        hits = [h for h in r.json().get("search", [])
                if name.lower() in [h.get("label", "").lower(),
                                    *(a.lower() for a in h.get("aliases", []))]]
        if not hits:
            return None
        r = http.get(API, params=dict(action="wbgetentities", ids="|".join(h["id"] for h in hits),
                                      props="claims", format="json"))
        r.raise_for_status()
        entities = r.json().get("entities", {})
    for hit in hits:  # search order is relevance order
        claims = entities.get(hit["id"], {}).get("claims", {})
        sites = sorted(claims.get("P856", []), key=lambda c: c.get("rank") != "preferred")
        for claim in sites:
            url = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
            if url and claim.get("rank") != "deprecated" and net.host_of(url):
                return url
    return None
