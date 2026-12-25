"""The whole path a person takes, through the real web routes."""
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.deps import get_auth_context
from app.main import app
from app.routers import cvs
from core import llm
from core.schemas import ParsedResume, Job
from services import store
from tests.fake_supabase import FakeSupabase

NAME = "Adébáyọ̀ Ọláṣẹ́gun"
CV_TEXT = f"""{NAME}
ade@example.com
Date of birth: 1 May 1995
Work Experience
Support Officer, First Example Bank, Jan 2021 - Present
Handled 60 calls daily
Education
B.Sc Economics, Example University, 2019
Skills
Excel, SQL
""" + "Volunteer at the community library on weekends. " * 3
JOB = "Customer Support Specialist at Acme. You will answer customers by phone and chat. " * 3 + "You must live in the United States."
PARSED = dict(full_name=NAME, email="ade@example.com", skills=["Excel", "SQL"],
              jobs=[dict(title="Support Officer", company="First Example Bank", start="Jan 2021", end="Present",
                         bullets=["Handled 60 calls daily"])],
              education=[dict(qualification="B.Sc Economics", institution="Example University", year="2019")])
CHECK = dict(job_title="Customer Support Specialist", company="Acme",
             requirements=[dict(name="Phone support", found=True), dict(name="Zendesk", found=False), dict(name="Salesforce", found=False)],
             questions=[dict(name="Zendesk", question="The job asks for Zendesk. Have you used it?", category="tool", importance="high"),
                        dict(name="Salesforce", question="Have you used Salesforce?", category="tool", importance="high")],
             place=dict(limited=True, places="the United States", quote="You must live in the United States."))
RESUME = {**PARSED, "headline": "Customer Support Specialist", "summary": "Support officer handling 60 calls daily.",
          "skills": ["Zendesk", "SQL", "Excel"],
          "jobs": [{**PARSED["jobs"][0], "bullets": ["Resolved 60 customer calls daily"]}]}
FILLER = "I would bring the same calm and careful approach to your customers every single day of the week. "
LETTER = dict(company_name="Acme", greeting="Dear Hiring Manager,", hook=FILLER, body_paragraph_1="I handle 60 calls daily. " + FILLER,
              body_paragraph_2=FILLER * 2, closing="Thank you.", sign_off="Sincerely,", full_text="x")
ANSWERS = {"answers": [{"answer": "little", "detail": "Tried it at the bank"}, {"answer": "no"}]}


@pytest.fixture
def site(monkeypatch):
    db, user = FakeSupabase(), SimpleNamespace(id="ada", email="ada@example.com")
    prompts, replies = [], {"parse": PARSED, "check": CHECK, "resume": RESUME, "letter": LETTER}

    def ai(client, system, prompt, max_tokens=4000):
        kind = ("parse" if "Parse the resume text" in prompt else "check" if "Compare the resume with the job advert" in prompt
                else "resume" if "Rewrite the resume" in prompt else "letter")
        prompts.append((kind, prompt))
        reply = replies[kind]
        return json.dumps(reply) if reply is not None else None

    monkeypatch.setattr(llm, "call_llm", ai)
    monkeypatch.setattr(cvs, "get_openai_client", lambda: None)
    cvs._recent_reads.clear()
    app.dependency_overrides[get_auth_context] = lambda: SimpleNamespace(user=user, supabase=db)
    yield SimpleNamespace(web=TestClient(app), db=db, user=user, prompts=prompts, replies=replies)
    app.dependency_overrides.clear()


def start(site, job=JOB):
    assert site.web.put("/api/cv", json={"text": CV_TEXT, "file_name": "ade.pdf"}).status_code == 200
    return site.web.post("/api/jobs", json={"job_text": job})


def finish(site):
    job = start(site).json()
    return site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).json()


def give_pass(site, *codes, days=7):
    site.db.tables["profiles"] = [{"plan": "pro", "plan_expires_at": (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()}]
    site.db.tables["payments"] = [{"user_id": "ada", "plan_code": c, "status": "success"} for c in codes]


def test_from_cv_to_download(site):
    job = start(site).json()
    assert (job["matched"], job["wanted"], job["job_title"], job["company"]) == (1, 3, "Customer Support Specialist", "Acme")
    assert job["place_warning"]["places"] == "the United States" and len(job["questions"]) == 2
    assert site.web.get("/api/me").json()["jobs_left"] == 1  # looking is free

    job = site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).json()
    assert job["status"] == "ready" and job["resume"]["jobs"][0]["bullets"] == ["Resolved 60 customer calls daily"]
    changes = " / ".join(job["changes"])
    for expected in ("Rewrote 1 line about", "answers about Zendesk", "Left out Salesforce", "Removed your date of birth"):
        assert expected in changes
    assert "ONLY A LITTLE" in next(p for kind, p in site.prompts if kind == "resume")
    assert site.web.get("/api/me").json()["jobs_left"] == 0

    job = site.web.post(f"/api/jobs/{job['id']}/letter").json()
    assert job["letter_text"].endswith(NAME)
    for document in ("cv.pdf", "cv.docx", "letter.pdf", "letter.docx"):
        reply = site.web.get(f"/api/jobs/{job['id']}/download/{document}")
        assert reply.status_code == 200 and reply.content[:2] in (b"%P", b"PK")
        assert "Acme" in reply.headers["content-disposition"]


def test_second_job_needs_a_pass_and_says_so_before_any_ai_work(site):
    finish(site)
    before = len(site.prompts)
    reply = site.web.post("/api/jobs", json={"job_text": JOB})
    assert reply.status_code == 402 and "free job" in reply.json()["detail"] and len(site.prompts) == before
    give_pass(site, "weekly")
    assert site.web.post("/api/jobs", json={"job_text": JOB}).status_code == 200
    assert "parse" not in [kind for kind, _ in site.prompts[before:]]  # the saved CV is reused


@pytest.mark.parametrize("codes,expected", [(["weekly"], 21), (["weekly", "monthly"], 71), (["quarterly"], 151), ([], 51)])
def test_jobs_in_each_pass(site, codes, expected):
    give_pass(site, *codes)
    assert site.web.get("/api/me").json()["jobs_left"] == expected


def test_expired_pass_stops_working(site):
    finish(site)
    give_pass(site, "weekly", days=-1)
    assert site.web.get("/api/me").json() ["jobs_left"] == 0


def test_two_taps_use_one_job(site):
    job = finish(site)
    assert site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).json()["status"] == "ready"
    assert [u["kind"] for u in site.db.tables["usage"]].count("resume_gen") == 1


def test_job_already_being_written_is_not_started_again(site):
    job = start(site).json()
    row = site.db.tables["applications"][0]
    row.update(status="writing", updated_at=datetime.now(timezone.utc).isoformat())
    assert site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).json()["status"] == "writing"
    row["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()  # the server restarted
    assert site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).json()["status"] == "ready"


def test_failed_writing_costs_nothing_and_can_be_retried(site):
    job = start(site).json()
    site.replies["resume"] = None
    assert site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).status_code == 502
    assert site.web.get("/api/me").json()["jobs_left"] == 1
    assert site.web.get(f"/api/jobs/{job['id']}").json()["status"] == "questions"
    site.replies["resume"] = RESUME
    assert site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).json()["status"] == "ready"


def test_nothing_is_given_away_if_it_cannot_be_counted(site):
    job = start(site).json()
    site.db.broken = "usage"
    assert site.web.post(f"/api/jobs/{job['id']}/write", json=ANSWERS).status_code == 503
    assert site.db.tables["applications"][0]["resume"] is None


def test_edits_are_saved_downloaded_and_remembered(site):
    job = finish(site)
    resume = {**job["resume"], "phone": "+234 800 000 0000", "summary": "My own words."}
    resume["jobs"][0]["bullets"].append("")
    assert site.web.patch(f"/api/jobs/{job['id']}", json={"resume": resume}).status_code == 200
    pdf = site.web.get(f"/api/jobs/{job['id']}/download/cv.pdf").content
    text = " ".join(pymupdf.open(stream=pdf, filetype="pdf")[0].get_text().split())
    assert "My own words." in text and "+234 800 000 0000" in text
    assert site.db.tables["cvs"][0]["parsed"]["phone"] == "+234 800 000 0000"  # right for the next job too

    resume["summary"] = "Cut costs by [X%]"
    site.web.patch(f"/api/jobs/{job['id']}", json={"resume": resume})
    reply = site.web.get(f"/api/jobs/{job['id']}/download/cv.pdf")
    assert reply.status_code == 422 and "[X%]" in reply.json()["detail"]


def test_edited_letter_is_what_gets_downloaded(site):
    job = finish(site)
    site.web.post(f"/api/jobs/{job['id']}/letter")
    site.web.patch(f"/api/jobs/{job['id']}", json={"letter_text": "Dear Ada,\n\nMine.\n\nBye,\nAdé"})
    pdf = site.web.get(f"/api/jobs/{job['id']}/download/letter.pdf").content
    text = pymupdf.open(stream=pdf, filetype="pdf")[0].get_text()
    assert "Mine." in text and "calm and careful" not in text


def test_other_people_cannot_see_or_change_my_cv(site):
    job = finish(site)
    site.user.id = "obi"
    url = f"/api/jobs/{job['id']}"
    assert site.web.get(url).status_code == 404
    assert site.web.get(url + "/download/cv.pdf").status_code == 404
    assert site.web.patch(url, json={"letter_text": "x"}).status_code == 404
    assert site.web.post(url + "/letter").status_code == 404
    site.web.delete(url)
    site.web.delete("/api/data")
    assert site.web.get("/api/jobs").json() == {"jobs": []} and len(site.db.tables["applications"]) == 1


def test_deleting(site):
    job = finish(site)
    site.web.delete("/api/cv")
    assert site.web.get("/api/me").json()["cv"] is None and len(site.web.get("/api/jobs").json()["jobs"]) == 1
    site.web.delete(f"/api/jobs/{job['id']}")
    assert site.web.get("/api/jobs").json()["jobs"] == []
    finish_again = start(site)
    assert finish_again.status_code == 402  # deleting doesn't bring back the free job
    site.web.delete("/api/data")
    assert not site.db.tables["cvs"] and not site.db.tables["applications"]


@pytest.mark.parametrize("text,words", [("https://jobs.example.com/123", "open links"), ("Support role", "too short")])
def test_unusable_adverts_are_explained(site, text, words):
    reply = start(site, text)
    assert reply.status_code == 400 and words in reply.json()["detail"]


def test_place_warning_must_be_in_the_advert(site):
    site.replies["check"] = {**CHECK, "place": dict(limited=True, places="Canada", quote="Canadians only")}
    assert start(site).json()["place_warning"] is None


def test_daily_limit_on_starting_jobs(site):
    codes = [start(site).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429


def upload(site, content, name="cv.pdf"):
    return site.web.post("/api/read-cv", files={"file": (name, content)})


def test_reading_files(site):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox((50, 50, 500, 700), "Ada Obi. Work Experience. " * 20)
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(0, 0, 9, 9), "uri": "https://www.linkedin.com/in/ada"})
    good = upload(site, doc.tobytes(), "photo.jpg")  # wrong name, right content
    assert good.status_code == 200 and "linkedin.com/in/ada" in good.json()["text"]
    blank = pymupdf.open(); blank.new_page()
    assert "scan" in upload(site, blank.tobytes()).json()["detail"]
    assert "PDF or a Word" in upload(site, b"hello").json()["detail"]
    assert upload(site, b"%PDF broken").status_code == 400
    assert upload(site, b"PK broken", "cv.docx").status_code == 400
    assert upload(site, b"%PDF" + b"0" * 5_300_000).status_code == 413
    assert [upload(site, b"x").status_code for _ in range(8)][-1] == 429


def test_everything_private_needs_signing_in():
    web = TestClient(app)
    some_id = "00000000-0000-0000-0000-000000000000"
    for method, path in [("get", "/api/me"), ("put", "/api/cv"), ("delete", "/api/cv"), ("delete", "/api/data"), ("delete", "/api/account"),
                         ("get", "/api/jobs"), ("post", "/api/jobs"), ("get", f"/api/jobs/{some_id}"), ("post", f"/api/jobs/{some_id}/write"),
                         ("post", f"/api/jobs/{some_id}/letter"), ("get", f"/api/jobs/{some_id}/download/cv.pdf")]:
        reply = web.request(method, path, **({"json": {}} if method in ("put", "post") else {}))
        assert reply.status_code in (401, 422), (method, path)
        assert reply.status_code == 401 or path in ("/api/cv", "/api/jobs")


def test_old_analyser_routes_are_gone():
    web = TestClient(app)
    for path in ("/api/analyze", "/api/parse-resume", "/api/generate-resume", "/api/generate-cover-letter", "/api/rewrite"):
        assert web.post(path, json={}).status_code == 404


def test_failed_sign_in_returns_to_the_site():
    reply = TestClient(app).get("/auth/callback?error=access_denied", follow_redirects=False)
    assert reply.status_code == 303 and reply.headers["location"] == "/?signin=failed"


def test_page_uses_versioned_files():
    html = TestClient(app).get("/").text
    assert re.search(r"/static/app\.js\?v=\w{10}", html) and re.search(r"/static/style\.css\?v=\w{10}", html)
