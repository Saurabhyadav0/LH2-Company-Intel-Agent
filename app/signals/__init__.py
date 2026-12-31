"""Signal collectors. Each returns (status, facts, context) and may raise; the caller isolates it.

A fact is {"text", "url", "identity"}. identity says how sure we are the fact is about *this*
company: "verified" (its own site, or an account the site and handle both tie to it) or
"name_match" (found by name only). The judge's confidence cap depends on it.
"""


def fact(text: str, url: str, identity: str = "verified") -> dict:
    return {"text": " ".join(text.split())[:400], "url": url, "identity": identity}
