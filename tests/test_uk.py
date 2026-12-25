"""UK applicants: where they are, what they may do, which jobs pass, and what forms are told."""

import pytest

from job_agent import actions, answers, config, dashboard, filters, sources
from job_agent.profile_sync import UK, authorized_in, work_authorization


def status(choice):
    return work_authorization(actions.AUTHORIZATION_UK[choice], UK)


def ask(label, choice, job=None, options=("Yes", "No")):
    field = {"key": "q", "label": label, "kind": "select", "options": list(options), "section": "main",
             "required": True}
    profile = {"contact": {"country": UK}, "work_authorization": status(choice) if choice else {}}
    job = {"location": "London, UK", "job_type": "internship", **(job or {})}
    return answers.from_profile(field, profile, job), answers.draft([field], profile, job, {})


@pytest.mark.parametrize("choice, right, now, later", [
    ("uk_citizen", True, False, False), ("uk_settled", True, False, False), ("uk_presettled", True, False, None),
    ("uk_student", True, False, True), ("uk_graduate", True, False, True), ("uk_skilled", None, True, True),
    ("uk_mobility", True, False, True), ("uk_other", True, False, None), ("uk_none", False, True, True)])
def test_every_uk_status_is_recognized(choice, right, now, later):
    auth = status(choice)
    assert authorized_in(auth) == (UK, right)
    assert (auth["requires_sponsorship_now"], auth["requires_sponsorship_future"]) == (now, later)
    assert "authorized_in_us" not in auth


RIGHT = "Do you have the right to work in the UK?"
SPONSOR = "Will you now or in the future require visa sponsorship?"


@pytest.mark.parametrize("label, choice, job, expected", [
    (RIGHT, "uk_citizen", {}, "Yes"), (RIGHT, "uk_student", {}, "Yes"), (RIGHT, "uk_none", {}, "No"),
    (RIGHT, "uk_skilled", {}, None),                                 # Tied to the employer: yours to say.
    (RIGHT, "uk_student", {"job_type": "full_time"}, None),          # A permanent job needs another visa.
    (RIGHT, "uk_graduate", {"job_type": "full_time"}, "Yes"),
    ("Do you have the unrestricted right to work in the UK?", "uk_student", {}, None),
    ("Do you have the right to work in the UK without sponsorship?", "uk_citizen", {}, "Yes"),
    ("Do you have the right to work in the UK without sponsorship?", "uk_graduate", {}, None),
    (SPONSOR, "uk_citizen", {}, "No"), (SPONSOR, "uk_student", {}, "Yes"), (SPONSOR, "uk_presettled", {}, None),
    # Another country, or a job whose country isn't clear: never answered from a UK status.
    ("Are you legally authorized to work in the United States?", "uk_citizen", {}, None),
    ("Are you authorized to work in the country where this job is located?", "uk_citizen", {"location": "NYC"}, None),
    ("Are you authorized to work in the country where this job is located?", "uk_citizen", {}, "Yes"),
    (SPONSOR, "uk_citizen", {"location": "London, UK; New York, NY"}, None),
    (SPONSOR, "uk_citizen", {"location": "Remote"}, None),
    (RIGHT, None, {}, None),                                         # No status set: nothing assumed.
])
def test_forms_are_told_only_what_your_status_settles(label, choice, job, expected):
    hit, (drafted, still_open) = ask(label, choice, job)
    assert (hit[0] if hit else None) == expected
    assert drafted[0]["value"] == expected and not still_open  # Unsettled ones never reach the model.


def test_an_answer_approved_for_another_job_is_not_reused(monkeypatch):
    field = {"key": "q", "label": RIGHT, "kind": "select", "options": ["Yes", "No"], "section": "main", "required": True}
    monkeypatch.setattr(answers, "load_bank", lambda: {answers.fingerprint(field): {"value": "Yes"}})
    profile = {"contact": {"country": UK}, "work_authorization": status("uk_student")}
    drafted, _ = answers.draft([field], profile, {"location": "London", "job_type": "full_time"}, {})
    assert drafted[0]["value"] is None


def test_uk_places():
    wanted = ["United Kingdom"]
    for place in ("London", "Edinburgh, UK", "Horsham, England", "Belfast, Northern Ireland", "Remote - UK", "Remote",
                  "Paris; Manchester", "Cambridge, UK"):
        assert filters.location_ok([place], wanted), place
    for place in ("Cambridge, MA", "London, ON", "London, Ontario", "New York, NY", "New England", "Sydney, New South Wales",
                  "Newcastle, Australia", "Dublin, Ireland", "Remote in USA", "Birmingham, AL", "Toronto, ON, Canada"):
        assert not filters.location_ok([place], wanted), place


def test_remote_means_remote_in_your_country():
    for place, uk, us in (("Remote - UK", True, False), ("Remote in USA", False, True), ("Remote", True, True),
                          ("Remote - EMEA", True, False), ("Remote, Spain", False, False)):
        assert filters.location_ok([place], ["Remote"], UK) == uk, place
        assert filters.location_ok([place], ["Remote"]) == us, place


def test_sponsorship_wording_only_sets_aside_what_your_visa_cannot_do():
    none, british = "We are unable to sponsor visas.", "You must be a British citizen."
    for choice, on_none, on_british in (("uk_citizen", 0, 0), ("uk_student", 0, 1), ("uk_graduate", 0, 1),
                                        ("uk_skilled", 1, 1), ("uk_none", 1, 1)):
        profile = {"work_authorization": status(choice)}
        assert bool(filters.sponsorship_problem(none, profile)) == bool(on_none), choice
        assert bool(filters.sponsorship_problem(british, profile)) == bool(on_british), choice


def test_uk_placements_and_degrees():
    for title in ("Industrial Placement - Software", "Year in Industry: Robotics", "Engineering Placement Student"):
        assert sources.guess_job_type(title) == "internship", title
    for title in ("Placement Manager", "Software Engineer", "Ad Placement Analyst"):
        assert sources.guess_job_type(title) == "full_time", title
    assert filters.degree_levels({"education": [{"degree": "BEng (Hons)"}]}) == {"Bachelor's"}
    assert filters.degree_levels({"education": [{"degree": "MEng"}]}) == {"Master's"}


def test_resume_address_and_profile_page():
    from job_agent.profile_sync import derive

    class Reads:
        def json(self, *_):
            return {"name": "Jo Bloggs", "email": "", "phone": "", "location": "London, UK",
                    "work_authorization_text": "", "education": []}

    profile, _ = derive(Reads(), "# Jo Bloggs\nLondon, UK")
    assert profile["contact"]["country"] == UK  # Not the US, for ending in two capitals.
    assert authorized_in(profile["work_authorization"]) is None

    app = dashboard.Dashboard(config.Settings.from_env(require_model=False), 0)
    (config.PROFILE_DIR / "resume-profile.yaml").unlink(missing_ok=True)
    assert 'label="United Kingdom"' in dashboard.page_profile(app, "").decode()
    actions.set_work_authorization(app.tracker, "uk_student")
    page = dashboard.page_profile(app, "").decode()
    assert "authorized in the United Kingdom: yes" in page and "later: yes" in page


def test_no_filter_in_your_own_words():
    for place in ("all over the world", "Anywhere", "worldwide", "any"):
        config.save_search({"locations": [place], "terms": ["anytime"]})
        assert config.load_search() == {"locations": ["any"], "terms": []}, place
    config.save_search({"locations": ["London", "Remote"], "terms": ["Summer 2027"]})
    assert config.load_search() == {"locations": ["London", "Remote"], "terms": ["Summer 2027"]}


def test_a_description_naming_no_job_uses_your_resume_and_uk_jobs_come_first(tmp_path):
    from job_agent import matching
    from job_agent.tracker import Tracker

    (config.PROFILE_DIR / "resume.md").write_text(
        "# Jo\njo@x.org · https://x.org\nRobotics Engineer\n\n## Experience\n### Barista\n")
    profile = {"contact": {"country": UK}, "education": [{"major": "Mechatronics"}],
               "preferences": {"description": "jobs that fit my profile"}}
    keep = matching.relevant(profile)
    assert keep("Robotics Intern") and keep("Mechatronics Placement") and not keep("Credit Profile Analyst")
    assert not matching.relevant({**profile, "preferences": {"description": "nursing jobs"}})("Robotics Intern")

    tracker = Tracker(tmp_path / "t.db")
    for n, place in enumerate(("Austin, TX", "Leeds, UK")):
        tracker.add_lead(f"https://job-boards.greenhouse.io/a{n}/jobs/{n + 1}", "s", f"A{n}", "Robotics Engineer", place)
    matching.keyword_rank(tracker, profile)
    ranked = {j["location"]: matching.keyword_score(j) for j in tracker.with_status("found")}
    assert ranked["Leeds, UK"] > ranked["Austin, TX"] > 0
