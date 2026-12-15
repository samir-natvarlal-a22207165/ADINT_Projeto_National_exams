from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import requests


def test_exam_selection_and_assignment(service, monkeypatch):
    exam_id, professor_id = str(uuid4()), str(uuid4())
    exam = {"id": exam_id, "course": "Algebra", "date": "2027-01-01"}

    def admin(method, url, **kwargs):
        data = [exam] if url.endswith("/api/exams") else exam
        return SimpleNamespace(status_code=200, json=lambda: data)

    monkeypatch.setattr(service.requests, "request", admin)
    client = service.app.test_client()
    assert exam_id.encode() in client.get("/assignments").data
    fields = {"exam_id": exam_id, "question_number": "1", "professor_id": professor_id, "professor_name": "Prof One"}
    assert client.post("/assignments", data=fields).status_code == 302
    fields["professor_id"] = str(uuid4())
    assert b"reassigned" in client.post("/assignments", data=fields, follow_redirects=True).data
    with service.app.app_context():
        assignment = service.ProfessorAssignment.query.one()
        assert assignment.professor_id == fields["professor_id"]
        assert assignment.exam_date == date(2027, 1, 1)
    monkeypatch.setattr(service.requests, "request", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("offline")))
    response = client.post("/assignments", data=fields)
    assert b"The admin service is not available" in response.data
