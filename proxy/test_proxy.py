"""Tests of the proxy against small stand-in services (run: pytest test_proxy.py)."""
import io
import os
import threading

import pytest
from flask import Flask, jsonify, redirect, request
from werkzeug.serving import make_server

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
SEEN = {}


def serve(app):
    server = make_server("127.0.0.1", 0, app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d" % server.server_port


def user_stub():
    app = Flask("users")
    users = {"1": ("pw1", "Ana Admin", "administrator"), "2": ("pw2", "Prof Pedro", "professor"),
             "3": ("pw3", "Sofia Student", "student"), "4": ("pw4", "Ivo Invig", "exam invigilator"),
             "5": ("pw5", "Joao Ão", "student")}

    @app.post("/api/login")
    def login():
        data = request.get_json()
        u = users.get(str(data["login"]))
        if not u or u[0] != data["password"]:
            return jsonify({"error": "invalid credentials"}), 401
        return jsonify({"id": int(data["login"]), "login": data["login"], "is_superuser": False, "name": u[1], "role": u[2], "student_number": None})
    return app


def admin_stub():
    app = Flask("admin")
    app.secret_key = "x"

    @app.get("/")
    def index():
        return redirect("/exams")

    @app.get("/exams")
    def exams():
        from flask import flash, get_flashed_messages
        SEEN["headers"] = dict(request.headers)
        SEEN["cookies"] = dict(request.cookies)
        resp = app.make_response(
            '<html><body><h1>Admin</h1><nav><a href="/exams">Exams</a><a href="/hidden">hidden</a></nav>'
            '<a href="/exams/schedule">schedule</a><form method="post" action="/exams/1/print"></form>'
            '<a href="https://example.org/x">ext</a><img src="//cdn/x.png"></body></html>')
        resp.set_cookie("session", "service-cookie")
        return resp

    @app.post("/exams/1/print")
    def print_():
        return redirect("http://127.0.0.1:%d/exams?done=1" % int(request.environ["SERVER_PORT"]))

    @app.get("/students")
    def students():
        SEEN["students_args"] = request.args.to_dict(flat=False)
        SEEN["students_headers"] = dict(request.headers)
        return "ok"
    return app


def correction_stub():
    app = Flask("correction")

    @app.route("/upload", methods=["POST"])
    def upload():
        f = request.files["file"]
        return jsonify({"name": f.filename, "size": len(f.read()), "n": request.form["n"]})

    @app.get("/corrections/1/image.png")
    def image():
        return app.response_class(PNG, mimetype="image/png")

    @app.get("/corrections")
    def corrections():
        return "list"
    return app


@pytest.fixture(scope="module")
def client():
    servers = []
    urls = {}
    for key, app in (("USER", user_stub()), ("ADMIN", admin_stub()), ("CORRECTION", correction_stub())):
        server, url = serve(app)
        servers.append(server)
        urls[key] = url
    for key, url in urls.items():
        os.environ[key + "_URL"] = url
    os.environ["PRINTING_URL"] = "http://127.0.0.1:1"  # nothing listens here
    import app as proxy
    proxy.app.config["TESTING"] = True
    yield proxy.app.test_client
    for s in servers:
        s.shutdown()


def login(c, ident, password):
    return c.post("/login", data={"login": ident, "password": password})


def test_unauthenticated_is_sent_to_login(client):
    c = client()
    r = c.get("/admin/exams?x=1")
    from urllib.parse import parse_qs, urlsplit
    assert r.status_code == 302 and urlsplit(r.location).path == "/login"
    assert parse_qs(urlsplit(r.location).query)["next"] == ["/admin/exams?x=1"]
    assert c.get("/").location.endswith("/login")


def test_unauthenticated_api_gets_401_json(client):
    r = client().get("/presence/api/anything")
    assert r.status_code == 401 and r.json == {"error": "authentication required"}


def test_bad_credentials(client):
    c = client()
    for ident, pw in (("1", "wrong"), ("99", "pw1"), ("abc", "pw1")):
        r = login(c, ident, pw)
        assert r.status_code == 401 and b"Invalid login or password" in r.data
    assert c.get("/").status_code == 302


def test_login_and_menu(client):
    c = client()
    r = login(c, "1", "pw1")
    assert r.status_code == 302 and r.location == "/"
    page = c.get("/").data.decode()
    assert "Schedule an exam" in page and "/admin/exams/schedule" in page
    assert "Upload scans" in page


def test_next_is_only_local(client):
    c = client()
    r = c.post("/login", data={"login": "1", "password": "pw1", "next": "//evil.example"})
    assert r.location == "/"
    c = client()
    r = c.post("/login", data={"login": "1", "password": "pw1", "next": "/admin/exams"})
    assert r.location == "/admin/exams"


def test_html_is_rewritten(client):
    c = client()
    login(c, "1", "pw1")
    html = c.get("/admin/exams").data.decode()
    assert 'href="/admin/exams/schedule"' in html
    assert 'action="/admin/exams/1/print"' in html
    assert 'href="https://example.org/x"' in html and 'src="//cdn/x.png"' in html  # untouched
    assert "hidden" not in html            # the service's own menu is gone
    assert "proxy-bar" in html and "Ana Admin (administrator)" in html


def test_identity_headers_and_no_spoofing_and_no_proxy_cookie(client):
    c = client()
    login(c, "1", "pw1")
    c.get("/admin/exams", headers={"X-User-Id": "999", "X-User-Role": "student"})
    h = SEEN["headers"]
    assert h["X-User-Id"] == "1" and h["X-User-Role"] == "administrator" and h["X-User-Name"] == "Ana%20Admin"
    assert "adint_proxy" not in SEEN["cookies"]


def test_service_cookie_is_scoped_and_sent_back(client):
    c = client()
    login(c, "1", "pw1")
    r = c.get("/admin/exams")
    cookies = r.headers.getlist("Set-Cookie")
    assert any(k.startswith("session=service-cookie") and "Path=/admin" in k for k in cookies)
    c.get("/admin/exams")
    assert SEEN["cookies"].get("session") == "service-cookie"


def test_redirects_stay_behind_the_proxy(client):
    c = client()
    login(c, "1", "pw1")
    assert c.get("/admin/").location == "/admin/exams"
    assert c.post("/admin/exams/1/print").location == "/admin/exams?done=1"


def test_roles_are_enforced(client):
    prof = client(); login(prof, "2", "pw2")
    assert prof.get("/admin/exams").status_code == 403
    assert prof.get("/admin/students").status_code == 403
    assert prof.get("/correction/upload").status_code == 403
    assert prof.get("/correction/corrections").status_code == 200
    stu = client(); login(stu, "3", "pw3")
    assert stu.get("/correction/corrections").status_code == 403
    assert stu.post("/admin/students").status_code == 403           # GET only
    assert stu.get("/admin/exams/schedule").status_code == 403
    adm = client(); login(adm, "1", "pw1")
    assert adm.get("/admin/api/exams").status_code == 401 or adm.get("/admin/api/exams").status_code == 403
    assert adm.get("/admin/api/exams").json == {"error": "Your role does not have access to this page."}
    assert adm.get("/correction/corrections").status_code == 403    # admins use assignments/upload
    assert adm.get("/admin/../correction/corrections").status_code in (403, 404)


def test_student_only_sees_own_enrollments(client):
    c = client(); login(c, "3", "pw3")
    c.get("/admin/students?by=id&student_typed=1&course=x")
    assert SEEN["students_args"] == {"by": ["id"], "student_typed": ["3"]}


def test_non_latin1_name_header(client):
    c = client(); login(c, "5", "pw5")
    assert c.get("/admin/students").status_code == 200
    assert SEEN["students_headers"]["X-User-Name"] == "Joao%20%C3%83o"


def test_multipart_upload_and_binary_download(client):
    c = client(); login(c, "1", "pw1")
    data = os.urandom(300_000)
    r = c.post("/correction/upload", data={"n": "7", "file": (io.BytesIO(data), "scan.pdf")},
               content_type="multipart/form-data")
    assert r.json == {"name": "scan.pdf", "size": 300_000, "n": "7"}
    p = client(); login(p, "2", "pw2")
    r = p.get("/correction/corrections/1/image.png")
    assert r.data == PNG and r.mimetype == "image/png"


def test_service_down_is_a_502_page(client):
    c = client(); login(c, "1", "pw1")
    r = c.get("/printing/exams")
    assert r.status_code == 502 and b"not available" in r.data


def test_unknown_service_and_logout(client):
    c = client(); login(c, "1", "pw1")
    assert c.get("/nothing/here").status_code == 404
    c.get("/logout", follow_redirects=True)                          # GET does not log out
    assert c.get("/admin/exams").status_code == 200
    assert c.post("/logout").location.endswith("/login")
    assert c.get("/admin/exams").status_code == 302
