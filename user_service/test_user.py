import io
import uuid

import pytest


def add(service, login="admin", role="administrator", **fields):
    user = service.build_user(dict(name=login or "Student", login=login, password="test-password", role=role, **fields))
    service.db.session.add(user)
    service.db.session.commit()
    return user


def test_roles_and_duplicates(service):
    from sqlalchemy import inspect
    with service.app.app_context():
        for index, role in enumerate(service.ROLES):
            user = add(service, "user%d" % index, role, student_number="123" if role == "student" else "")
            assert uuid.UUID(user.id).version == 4
            assert "password_hash" not in user.to_dict()
        assert inspect(service.db.engine).get_table_names() == ["users"]
        with pytest.raises(ValueError, match="login already exists"):
            add(service, "user0")
        with pytest.raises(ValueError, match="student number already exists"):
            add(service, "another", "student", student_number="123")
        with pytest.raises(ValueError, match="only allowed"):
            add(service, "another", student_number="456")
        fallback = add(service, "", "student", student_number="789")
        assert fallback.login == "789"


def test_login_api_and_filters(service):
    with service.app.app_context():
        student = add(service, "student", "student", student_number="123")
        student_id = student.id
    client = service.app.test_client()
    assert client.post("/api/login", json={"login": "STUDENT", "password": "test-password"}).json["id"] == student_id
    assert client.post("/api/login", json={"login": "student", "password": "bad"}).status_code == 401
    assert client.post("/api/login", json=[]).status_code == 400
    assert client.get("/api/users?student_numbers=123&role=student").json[0]["id"] == student_id
    assert client.get("/api/users?ids=bad").status_code == 400
    assert client.get("/api/users/by-login/student").json["login"] == "student"
    assert client.get("/api/users/123").status_code == 404


def test_superuser_and_bulk(service):
    with service.app.app_context():
        add(service, is_superuser="yes")
        add(service, "normal", "professor")
    client = service.app.test_client()
    assert "/login?next=" in client.get("/users").location
    assert client.post("/login", data={"login": "normal", "password": "test-password"}).status_code == 403
    response = client.post("/login", data={"login": "admin", "password": "test-password", "next": "//elsewhere"})
    assert response.location == "/users"
    assert b"Log out" in client.get("/users").data
    data = b"name,login,password,role,student_number\nOne,one,pw,student,11\nBad,one,pw,student,12\nTwo,two,pw,student,13\n"
    response = client.post("/users/bulk", data={"file": (io.BytesIO(data), "users.csv")})
    assert b"2 user(s) added" in response.data and b"login already exists" in response.data
    assert client.post("/logout").status_code == 302
