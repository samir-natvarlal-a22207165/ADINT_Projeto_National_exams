import io
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import pytest
import requests
from flask import Flask, jsonify, redirect, request
from urllib3._collections import HTTPHeaderDict
from werkzeug.datastructures import MultiDict

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
IDS = {str(number): str(uuid4()) for number in range(1, 6)}
EXAM, ANSWER = str(uuid4()), str(uuid4())
SEEN = {}


def user_stub():
    app = Flask("users")
    users = {"1": ("pw1", "Ana Admin", "administrator"), "2": ("pw2", "Prof Pedro", "professor"),
             "3": ("pw3", "Sofia Student", "student"), "4": ("pw4", "Ivo Invig", "exam invigilator"),
             "5": ("pw5", "Joao Ão", "student")}

    def record(login):
        user = users[login]
        return {"id": IDS[login], "login": login, "name": user[1], "role": user[2], "is_superuser": False,
                "student_number": 123 if login == "3" else (456 if login == "5" else None)}

    @app.post("/api/login")
    def login():
        data = request.get_json()
        user = users.get(data["login"])
        if not user or user[0] != data["password"]:
            return jsonify(error="invalid credentials"), 401
        return jsonify(record(data["login"]))

    @app.get("/api/users")
    def lookup():
        SEEN.setdefault("lookups", []).append(request.args.to_dict())
        if "login" in request.args:
            login = request.args["login"]
            return jsonify([record(login)] if login in users else [])
        numbers = request.args.get("student_numbers", "").split(",")
        return jsonify([record(login) for login in users if str(record(login)["student_number"]) in numbers])
    return app


def admin_stub():
    app = Flask("admin")

    @app.get("/")
    def index():
        return redirect("/exams")

    @app.get("/exams")
    def exams():
        SEEN["headers"], SEEN["cookies"] = dict(request.headers), dict(request.cookies)
        response = app.make_response(
            '<html><body><h1>Admin</h1><nav><a href="/hidden">hidden</a></nav>'
            '<a href="/exams/schedule">schedule</a><form method="post" action="/exams/%s/print"></form>'
            '<a href="https://example.org/x">ext</a><img src="//cdn/x.png"></body></html>' % EXAM)
        response.set_cookie("session", "service-cookie")
        return response

    @app.post("/exams/%s/print" % EXAM)
    def print_():
        return redirect("http://admin/exams?done=1")

    @app.get("/students")
    def students():
        SEEN["students_args"], SEEN["students_headers"] = request.args.to_dict(flat=False), dict(request.headers)
        return "ok"

    @app.post("/exams/%s/enroll" % EXAM)
    def enroll():
        SEEN["enrollment"] = request.files["file"].read().decode()
        SEEN["enroll_type"] = request.content_type
        return "enrolled"
    return app


def correction_stub():
    app = Flask("correction")

    @app.post("/upload")
    def upload():
        file = request.files["file"]
        return jsonify(name=file.filename, size=len(file.read()), n=request.form["n"])

    @app.get("/corrections/%s/image.png" % ANSWER)
    def image():
        return app.response_class(PNG, mimetype="image/png")

    @app.get("/corrections")
    def corrections():
        return "list"

    @app.post("/assignments")
    def assignments():
        SEEN["assignment"] = request.form.to_dict()
        return "assigned"
    return app


@pytest.fixture
def client(service, monkeypatch):
    SEEN.clear()
    stubs = {"users": user_stub(), "admin": admin_stub(), "correction": correction_stub()}
    for stub in stubs.values():
        @stub.before_request
        def key_check():
            assert request.headers.get("X-Internal-Key") == "dev-internal-key"
    monkeypatch.setattr(service, "USER_URL", "http://users")
    monkeypatch.setattr(service, "LOG_URL", "")
    monkeypatch.setattr(service, "SERVICES", {"admin": "http://admin", "correction": "http://correction",
                                            "presence": "http://offline", "grades": "http://offline", "log": "http://offline"})

    def send(method, url, params=None, data=None, files=None, cookies=None, headers=None, json=None, **kwargs):
        parts = urlsplit(url)
        if parts.hostname not in stubs:
            raise requests.ConnectionError("offline")
        upstream = stubs[parts.hostname].test_client()
        for name, value in (cookies or {}).items():
            upstream.set_cookie(name, value)
        if files:
            data = MultiDict(data or [])
            for name, (filename, contents, *rest) in files:
                contents = contents.read() if hasattr(contents, "read") else contents
                data.add(name, (io.BytesIO(contents), filename, rest[0] if rest else "application/octet-stream"))
        path = parts.path + ("?" + urlencode(params, doseq=True) if params else "")
        if isinstance(data, list):
            data = MultiDict(data)
        response = upstream.open(path, method=method, headers=headers, data=data, json=json)
        result = requests.Response()
        result.status_code, result._content = response.status_code, response.data
        result.headers.update(response.headers)
        result.raw = SimpleNamespace(headers=HTTPHeaderDict(response.headers.to_wsgi_list()))
        return result

    monkeypatch.setattr(service.requests, "request", send)
    return service.app.test_client


def login(client, number="1", password="pw1"):
    return client.post("/login", data={"login": number, "password": password})


def test_unauthenticated(client):
    browser = client()
    response = browser.get("/admin/exams?x=1")
    assert response.status_code == 302
    assert parse_qs(urlsplit(response.location).query)["next"] == ["/admin/exams?x=1"]
    assert browser.get("/presence/api/anything").status_code == 401
    assert browser.get("/").status_code == 302


def test_login_session_and_menu(client):
    browser = client()
    for number, password in (("1", "wrong"), ("99", "pw1")):
        assert b"Invalid login or password" in login(browser, number, password).data
    assert login(browser).location == "/"
    with browser.session_transaction() as session:
        assert set(session["user"]) == {"id", "login", "name", "role", "is_superuser"}
    html = browser.get("/").text
    assert "Dashboard" in html and "/log/logs" in html and "/admin/sheets" in html


def test_next_is_local(client):
    for target, expected in (("//evil.example", "/"), ("/admin/exams", "/admin/exams")):
        assert client().post("/login", data={"login": "1", "password": "pw1", "next": target}).location == expected


def test_html_cookies_and_headers(client):
    browser = client()
    login(browser)
    response = browser.get("/admin/exams", headers={"X-User-Id": "spoof", "X-User-Role": "student"})
    assert 'href="/admin/exams/schedule"' in response.text
    assert 'action="/admin/exams/%s/print"' % EXAM in response.text
    assert 'href="https://example.org/x"' in response.text and 'src="//cdn/x.png"' in response.text
    assert "hidden" not in response.text and "proxy-bar" in response.text
    assert SEEN["headers"]["X-User-Id"] == IDS["1"]
    assert SEEN["headers"]["X-User-Name"] == "Ana%20Admin"
    assert "adint_proxy" not in SEEN["cookies"]
    assert any("session=service-cookie" in value and "Path=/admin" in value for value in response.headers.getlist("Set-Cookie"))
    browser.get("/admin/exams")
    assert SEEN["cookies"]["session"] == "service-cookie"


def test_redirects_and_logout(client):
    browser = client()
    login(browser)
    assert browser.get("/admin/").location == "/admin/exams"
    assert browser.post("/admin/exams/%s/print" % EXAM).location == "/admin/exams?done=1"
    assert browser.get("/logout", follow_redirects=True).status_code in (404, 405)
    assert browser.get("/admin/exams").status_code == 200
    assert browser.post("/logout").location == "/login"
    assert browser.get("/admin/exams").status_code == 302


def test_access_and_student_restriction(client, service):
    professor = client()
    login(professor, "2", "pw2")
    for path in ("/admin/exams", "/correction/upload", "/log/logs"):
        assert professor.get(path).status_code == 403
    assert professor.get("/correction/corrections").status_code == 200
    assert service.is_allowed("professor", "presence", "GET", "/")
    student = client()
    login(student, "3", "pw3")
    student.get("/admin/students?student_id=%s&course=x" % IDS["1"])
    assert SEEN["students_args"] == {"student_id": [IDS["3"]]}
    admin = client()
    login(admin)
    assert admin.get("/admin/api/exams").status_code == 403
    assert admin.get("/printing/exams").status_code == 404
    assert admin.get("/admin/exams/1/enroll").status_code == 403
    assert admin.get("/correction/corrections").status_code == 403
    assert service.is_allowed("administrator", "log", "GET", "/traces/" + EXAM)


def test_multipart_and_binary(client):
    admin = client()
    login(admin)
    response = admin.post("/correction/upload", data={"n": "7", "file": (io.BytesIO(b"x" * 300000), "scan.pdf")})
    assert response.json == {"name": "scan.pdf", "size": 300000, "n": "7"}
    professor = client()
    login(professor, "2", "pw2")
    assert professor.get("/correction/corrections/%s/image.png" % ANSWER).data == PNG
    student = client()
    login(student, "5", "pw5")
    student.get("/admin/students")
    assert SEEN["students_headers"]["X-User-Name"] == "Joao%20%C3%83o"
    assert professor.get("/presence/").status_code == 502


def test_enrollment_validator(client):
    browser = client()
    login(browser)
    path = "/admin/exams/%s/enroll" % EXAM
    response = browser.post(path, data={"file": (io.BytesIO(b"student_number\n123\n123\n456\n"), "input.csv")})
    assert response.status_code == 200
    assert SEEN["enrollment"].splitlines() == ["student_id,student_number", IDS["3"]+",123", IDS["5"]+",456"]
    assert "multipart/form-data; boundary=" in SEEN["enroll_type"]
    for csv, text in ((b"student_number\n999\n", b"999"), (b"student_number\nabc\n", b"line 2"),
                      (b"student_number\n\"\"\n", b"line 2")):
        SEEN.pop("enrollment", None)
        response = browser.post(path, data={"file": (io.BytesIO(csv), "input.csv")})
        assert response.status_code == 400 and text in response.data
        assert "enrollment" not in SEEN


def test_professor_validator(client):
    browser = client()
    login(browser)
    response = browser.post("/correction/assignments", data={"exam_id": EXAM, "professor_login": "2", "professor_id": "spoof"})
    assert response.status_code == 200
    assert SEEN["assignment"] == {"exam_id": EXAM, "professor_id": IDS["2"], "professor_name": "Prof Pedro"}
    assert b"Unknown professor login" in browser.post("/correction/assignments", data={"professor_login": "bad"}).data
    assert b"That user is not a professor" in browser.post("/correction/assignments", data={"professor_login": "3"}).data
