"""Downloads through the real web routes."""
import json

import pytest
from fastapi.testclient import TestClient

from app.deps import get_auth_context
from app.main import app


@pytest.fixture
def web():
    app.dependency_overrides[get_auth_context] = lambda: None
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("kind,start", [("pdf", b"%PDF"), ("docx", b"PK")])
def test_yoruba_name_downloads(web, kind, start):
    resume = {"full_name": "Adébáyọ̀ Ọláṣẹ́gun", "email": "ade@example.com"}
    reply = web.post(f"/api/export/resume/form?format={kind}", data={"data": json.dumps(resume)})
    assert reply.status_code == 200 and reply.content.startswith(start)


def test_blank_gives_a_clear_message(web):
    resume = {"full_name": "Ada", "email": "a@example.com", "summary": "Cut costs by [X%]"}
    reply = web.post("/api/export/resume/form?format=pdf", data={"data": json.dumps(resume)})
    assert reply.status_code == 422 and "[X%]" in reply.json()["detail"]


def test_cover_letter_downloads(web):
    letter = {"company_name": "Chukwụ & Sons", "full_text": "Dear Ada,\n\nHello.\n\nSincerely,\nObi"}
    reply = web.post("/api/export/cover-letter/form", data={"data": json.dumps(letter)})
    assert reply.status_code == 200
