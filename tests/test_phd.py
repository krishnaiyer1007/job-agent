"""PhD outreach: fit, the draft's checks, and what may be sent without you."""

import json
import time
from contextlib import closing

import pytest

from job_agent import config, phd, research_watch

BODY = "Robotics project. A 2:1 is required. Ask Dr Ada Smith, ada.smith@example.ac.uk."
MAIL = {"subject": "PhD in robotics, PhD enquiry", "body": "Dear Dr Smith,\n\n" + "I built a robot arm for class. " * 20}


class Model:
    def __init__(self, **fit):
        self.fit = {"score": 80, "eligible": "yes", "reason": "r", "blocker": "", "contact_name": "Dr Ada Smith",
                    "contact_email": "ada.smith@example.ac.uk", **fit}
        self.asked = []

    def json(self, system, user, schema, name):
        self.asked.append(name)
        if name == "phd_email":
            return dict(MAIL)
        return {"results": [{"id": a["id"], **self.fit} for a in json.loads(user)["adverts"]]}


class Ctx:
    headless = None

    def __init__(self, llm):
        self.llm = llm


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load_profile", lambda: {"contact": {"name": "Sam Lee", "email": "sam@example.org"}})
    monkeypatch.setattr(config, "read_master_resume", lambda: "# Sam Lee\nRobot arm")
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF")
    monkeypatch.setattr(phd.pipeline, "tailored_resume", lambda *a, **k: ({}, {"pdf": str(cv)}))
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    monkeypatch.delenv("PHD_EMAIL_LIMIT", raising=False)
    sent = []

    class Smtp:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, *a):
            pass

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(phd.smtplib, "SMTP_SSL", Smtp)
    return sent


def add(*links, body=BODY):
    jobs = [{"title": "PhD in robotics", "link": f"https://example.org/{n}", "summary": body, "deadline": "",
             "publicationDate": "", "employer": "Uni"} for n in links]
    with closing(phd.connect()) as db:
        research_watch.ingest(db, "t", "role", json.dumps(jobs).encode())


def test_without_a_password_the_email_is_written_not_sent(setup):
    add("a")
    model = Model()
    assert "1 email(s) written, 0 sent" in phd.run(Ctx(model))
    doc = phd.phds()[0][1]
    assert doc["to"] == "ada.smith@example.ac.uk" and not doc["problems"] and setup == []
    phd.run(Ctx(model))
    assert model.asked == ["phd_fit", "phd_email"]  # Nothing is judged or written twice.


def test_with_a_password_one_email_a_person_goes_out_with_the_cv(setup, monkeypatch):
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    add("a", "b")
    phd.run(Ctx(Model()))
    phd.run(Ctx(Model()))
    assert len(setup) == 1 and setup[0]["To"] == "ada.smith@example.ac.uk"
    assert [p.get_filename() for p in setup[0].iter_attachments()] == ["cv.pdf"]


@pytest.mark.parametrize("fit, written", [
    ({"eligible": "no"}, 0), ({"eligible": "unclear"}, 1), ({"score": 40}, 0),
    ({"contact_email": "someone@else.com"}, 0),  # Not in the advert.
])
def test_what_is_never_sent_without_you(setup, monkeypatch, fit, written):
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    add("a")
    assert f"{written} email(s) written, 0 sent" in phd.run(Ctx(Model(**fit)))
    assert setup == []


def test_the_daily_limit_and_a_broken_off_send(setup, monkeypatch):
    doc = {"body": "x", "to": "a@b.c"}
    monkeypatch.setenv("PHD_EMAIL_LIMIT", "1")
    assert phd.blocked(doc, {}) == ""
    assert "limit" in phd.blocked(doc, {"o": {"to": "z@b.c", "sent_at": time.time()}})
    assert "already" in phd.blocked({**doc, "sending": True}, {})
    assert "already emailed" in phd.blocked(doc, {"o": {"to": "A@b.c", "sent_at": 1}})


def test_a_draft_with_a_placeholder_or_an_invented_number_is_held():
    assert phd.problems(MAIL, "resume") == []
    for extra in ("[Your name]", "I have a visa.", "It cut time by 47%."):
        assert phd.problems({**MAIL, "body": MAIL["body"] + extra}, "resume")
