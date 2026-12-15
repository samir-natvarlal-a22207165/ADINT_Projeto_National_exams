import io
from datetime import date
from uuid import uuid4


def test_enrollment_and_student_filter(service):
    first, second = str(uuid4()), str(uuid4())
    with service.app.app_context():
        exam = service.Exam(course="Algebra", date=date(2027, 1, 1))
        service.db.session.add(exam)
        service.db.session.commit()
        exam_id = exam.id
    client = service.app.test_client()
    csv = "student_id,student_number\n%s,123\n%s,456\n%s,123\nbad,9\n" % (first, second, first)
    response = client.post("/exams/%s/enroll" % exam_id, data={"file": (io.BytesIO(csv.encode()), "students.csv")})
    assert b"2 student(s) enrolled, 1 already enrolled" in response.data
    assert b"line 5" in response.data
    response = client.get("/students?student_id="+second, headers={"X-User-Id": first, "X-User-Role": "student"})
    assert b"123" in response.data and b"456" not in response.data
    assert b'name="student_id"' not in response.data
    assert client.get("/students", headers={"X-User-Role": "student"}).status_code == 403
    response = client.post("/exams/%s/students/%s/unenroll" % (exam_id, second), headers={"Referer": "https://elsewhere"})
    assert response.location == "/students"
    assert client.get("/api/exams/123").status_code == 404
    assert client.get("/api/exams/%s/students" % exam_id).json == [first]
