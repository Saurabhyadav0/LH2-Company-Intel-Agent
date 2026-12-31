"""API behaviour, URL safety, and the real browser against a local page."""
import http.server
import threading

import pytest
from conftest import table
from fastapi.testclient import TestClient

from app import config, main, net, pipeline
from app.sheet import column
from app.signals import website


@pytest.fixture
def client(database):
    with TestClient(main.app) as c:
        yield c


def test_trigger_then_query(client, world, make_sheet, monkeypatch):
    sheet = make_sheet(["Acme", "acme.com"])
    monkeypatch.setattr(pipeline.sheets, "open_sheet", lambda: sheet)
    assert client.post("/api/run").status_code == 202
    for t in threading.enumerate():
        if t is not threading.current_thread() and getattr(t, "_target", None) is pipeline.execute:
            t.join(20)
    assert table(sheet)[0]["Status"] == "done"
    assert client.get("/api/runs").json()[0]["status"] == "done"
    assert client.get("/api/companies?fit=strong_fit").json()[0]["key"] == "acme.com"
    assert client.get("/api/companies?fit=not_fit").json() == []
    detail = client.get("/api/companies/acme.com").json()
    assert detail["verdict"]["evidence"] and len(detail["signals"]) == 4
    assert client.get("/api/companies/nope.com").status_code == 404
    assert client.get("/").status_code == 200


def test_second_trigger_joins_the_active_run(client, monkeypatch):
    monkeypatch.setattr(config, "EXECUTION", "github")
    sent = []

    def post(url, **kw):
        sent.append(kw["json"]["inputs"]["run_id"])
        return main.httpx.Response(204, request=main.httpx.Request("POST", url))
    monkeypatch.setattr(main.httpx, "post", post)
    first, second = client.post("/api/run"), client.post("/api/run")
    assert (first.status_code, second.status_code) == (202, 200)
    assert sent == [first.json()["run"]["id"]] == [second.json()["run"]["id"]]


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://169.254.169.254/latest", "file:///etc/passwd",
                                 "http://localhost:8000", "http://[::1]/", "http://10.0.0.1"])
def test_private_addresses_are_refused(url):
    with pytest.raises(net.UnsafeURL):
        net.assert_public(url)


def test_names():
    assert net.host_of("HTTPS://www.Acme.com/x?y") == "acme.com"
    assert net.host_of("not a url") == "" and net.host_of("") == ""
    assert net.label_of("shop.acme.co.uk") == "acme" and net.label_of("acme.ai") == "acme"
    assert [column(i) for i in (0, 25, 26, 701)] == ["A", "Z", "AA", "ZZ"]


PAGES = {
    "/robots.txt": "User-agent: *\nDisallow: /private\n",
    "/": """<title>Acme</title><h1>Acme</h1><div id=a></div><a href="/research">Research</a>
<script>document.getElementById('a').innerText='We train our own speech models on clinical recordings.'</script>""",
    "/research": "<title>Research</title><p>Our reinforcement learning agents are evaluated on benchmarks.</p>",
    "/private": "<title>Private</title>",
    "/wall": "<title>Just a moment...</title><p>Verify you are human</p>",
}


@pytest.fixture
def site(monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/plain" if "robots" in self.path else "text/html")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(net, "is_public_host", lambda h: True)
    website._guard.seen.clear()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_browser_reads_client_rendered_text_and_follows_links(site):
    status, facts, context = website.collect({"website": site})
    text = " ".join(f["text"] for f in facts)
    assert status == "ok"
    assert "We train our own speech models" in text  # only exists after JavaScript has run
    assert "reinforcement learning agents" in text and f"{site}/research" in context["links"]


@pytest.mark.parametrize("path", ["/wall", "/private"])
def test_bot_walls_and_robots_txt_are_respected(site, path):
    assert website.collect({"website": site + path})[:2] == ("blocked", [])
