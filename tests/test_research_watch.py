"""The research feeds: what counts as a lead, storage, ideas, and the Research page."""

import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

import pytest

from job_agent import config, dashboard, research_watch, worker
from job_agent.research_watch import classify, connect, idea, ingest, leads, parse
from test_dashboard import request

RSS = (b"<rss><channel><item><title>Robotics Research Assistant</title><link>https://example.org/1</link>"
       b"<description>Part-time fully remote</description></item></channel></rss>")
ATOM = (b'<feed xmlns="urn:test"><entry><title>Machine learning &amp;lt;script&amp;gt;</title><link href="https://example.org/2"/>'
        b"<summary>Simulation</summary></entry></feed>")


class Local:
    def __init__(self, reply):
        self.reply = reply

    def available(self):
        return True

    def json(self, system, user, schema, name):
        assert "Simulation" in user
        return self.reply


@pytest.mark.parametrize("title, body, label", [
    ("Part-time PhD in robotics", "fully remote", "PhD"),
    ("Seeking collaborators for robotics", "part-time fully remote", "Part-time remote collaboration"),
    ("Robotics research assistant", "0.4 FTE 100% remote", "Part-time remote lead"),
    ("PhD in Robotics", "", "PhD"),
    ("Robotics PhD studentship", "", "PhD"),
    ("Full-time PhD in robotics", "on campus", "PhD"),
    ("Doktorand inom maskininlärning", "", "PhD"),
    ("Stipendiat", "Autonome systemer", "PhD"),
    ("PhD studentship in medieval history", "", None),
    ("PhD studentship in medieval history", "x" * 1000 + " robotics", None),
    ("Postdoctoral researcher in robotics", "", None),
    ("Assistant Professor (PhD) in robotics", "", None),
    ("Remote Research Assistant", "Robotics", None),
    ("Research assistant in simulation", "PhD required", None),
    ("Seeking collaborators for robotics", "remote", None),
    ("Research Assistant", "Linguistics", None),
    *[("Robotics research assistant", body, None) for body in (
        "part-time", "fully remote", "part-time hybrid", "part-time not fully remote",
        "part-time fully remote with campus visits", "full-time fully remote", "part-time remote sensing",
        "part-time fully remote with on-site meetings")],
])
def test_roles_need_part_time_and_remote(title, body, label):
    assert classify("role", title, body) == label


def test_ingest_keeps_one_row_and_drops_a_listing_that_changed():
    with closing(connect()) as db:
        assert ingest(db, "t", "role", RSS) == (1, 1)
        first = leads(db)[0]["first_seen"]
        assert ingest(db, "t", "role", RSS) == (1, 0)
        assert leads(db)[0]["first_seen"] == first
        ingest(db, "t", "role", RSS.replace(b"Part-time", b"Full-time"))
        assert leads(db) == []


def test_json_sources_and_closing_dates():
    norway = [{"title": "PhD in robotics", "link": "https://example.org/n", "summary": None, "deadline": "04.01.2099",
               "publicationDate": "04.12.2026", "employer": "NTNU"}]
    sweden = {"hits": [{"headline": "PhD in robotics", "webpage_url": "https://example.org/s", "employer": None,
                        "description": {"text": "x"}, "application_deadline": "2020-01-15T23:59:59"}]}
    with closing(connect()) as db:
        ingest(db, "n", "role", json.dumps(norway).encode())
        ingest(db, "s", "role", json.dumps(sweden).encode())
        assert [(r["url"], r["deadline"], r["authors"]) for r in leads(db)] == [
            ("https://example.org/n", "2099-01-04", "NTNU")]  # The closed one is hidden.
    assert research_watch.day("Mon, 01 Feb 2027 12:55:00 GMT") == "2027-02-01"
    assert research_watch.day("soon") == research_watch.day("") == ""


def test_a_dropped_connection_is_tried_again(monkeypatch):
    calls = []

    def drop(request, timeout):
        calls.append(request)
        raise research_watch.URLError("dropped")

    monkeypatch.setattr(research_watch, "urlopen", drop)
    monkeypatch.setattr(research_watch.time, "sleep", lambda s: None)
    with pytest.raises(research_watch.URLError):
        research_watch.fetch("https://example.org/")
    assert len(calls) == 3


def test_phds_with_a_topic_in_the_title_come_first():
    row = {"summary": "robotics", "deadline": "", "publicationDate": "", "employer": ""}
    jobs = [{**row, "title": "PhD in robotics", "link": "https://example.org/a"},
            {**row, "title": "PhD position", "link": "https://example.org/b"}]
    with closing(connect()) as db:
        ingest(db, "n", "role", json.dumps(jobs).encode())
        assert [r["url"][-1] for r in leads(db)] == ["a", "b"]


def test_quotes_are_the_listings_own_words():
    body = "Join us. This is a fully funded post. Open to UK home students only. The closing date is 3 May. Bye."
    assert research_watch.quotes(body) == {
        "Funding": "This is a fully funded post.", "Eligibility": "Open to UK home students only.",
        "Deadline": "The closing date is 3 May."}
    assert research_watch.quotes("Nothing here") == {}
    assert research_watch.quotes("word " * 60 + "stipend")["Funding"].startswith("word ")
    item = RSS.replace(b"Part-time fully remote", b"Closing Date: 26 February 2027 Category: Studentships")
    assert next(parse(item))["deadline"] == "2027-02-26"


def test_bad_feeds_and_links_are_refused():
    for data in (b"<html/>", b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>'):
        with pytest.raises(ValueError):
            list(parse(data))
    assert list(parse(RSS.replace(b"https://", b"javascript:"))) == []
    with pytest.raises(ValueError):
        research_watch.fetch("file:///etc/passwd")


def test_scan_reads_your_feeds_and_survives_one_failing():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/ok" else 500)
            self.end_headers()
            self.wfile.write(RSS)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    own = config.PROFILE_DIR / "research-feeds.json"
    try:
        own.write_text(json.dumps({"Bad": ["role", base + "/bad", 5], "Good": ["role", base + "/ok", 5]}))
        result = worker.HANDLERS["research_scan"]({}, None, print)
        assert "Good: 1 new of 1 read" in result and "Bad failed" in result
        with pytest.raises(RuntimeError):
            research_watch.scan(only=["Bad"])
    finally:
        server.shutdown()
        server.server_close()


def test_idea_needs_a_stored_paper_a_model_and_every_field():
    with closing(connect()) as db:
        ingest(db, "t", "paper", ATOM)
    full = {"hypothesis": "x", "experiment": "y", "caveats": "z"}
    assert idea("https://example.org/2", Local(full))["sources"][0]["url"] == "https://example.org/2"
    for url, local in (("https://example.org/none", Local(full)), ("https://example.org/2", None),
                       ("https://example.org/2", Local({**full, "caveats": " "}))):
        with pytest.raises(ValueError):
            idea(url, local)


def test_research_page_escapes_filters_and_queues(monkeypatch):
    monkeypatch.setattr(dashboard.Dashboard, "ensure_worker", lambda self: None)
    with closing(connect()) as db:
        ingest(db, "t", "paper", ATOM)
        ingest(db, "t", "role", RSS)
        ingest(db, "t", "role", RSS.replace(b"Research Assistant", b"PhD").replace(b"org/1", b"org/3"))
    app = dashboard.Dashboard(config.Settings.from_env(require_model=False), 0)
    server = ThreadingHTTPServer(("127.0.0.1", 0), None)
    app.port = server.server_port
    server.RequestHandlerClass = dashboard.handler_for(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, page, _ = request(app.port, "GET", "/research")
        assert status == 200 and "&lt;script&gt;" in page and "learning <script>" not in page
        assert page.index("Robotics Research Assistant") < page.index("Machine learning")  # Roles first.
        assert "Machine learning" not in request(app.port, "GET", "/research?q=assistant")[1]
        only = request(app.port, "GET", "/research?show=phd")[1]
        assert "Robotics PhD" in only and "Research Assistant" not in only and "Machine learning" not in only
        assert request(app.port, "POST", "/research/scan", "")[0] == 403
        assert request(app.port, "POST", "/research/scan", f"token={app.token}")[0] == 303
        assert [t["kind"] for t in app.tracker.tasks()] == ["research_scan"]
    finally:
        server.shutdown()
        server.server_close()
