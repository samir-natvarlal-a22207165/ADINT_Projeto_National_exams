"""browser entry point; PROXY_SECRET_KEY defaults to a random key at startup."""
import csv
import io
import os
import sys
import re
from urllib.parse import quote, urlsplit

import requests
from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from config import ACCESS, LOG_URL, MENU, SERVICES, SLOW, SLOW_TIMEOUT, USER_URL, VALIDATORS
from tracing import init_tracing, logged_request

app = Flask(__name__, static_folder=None)
app.config.update(
    SECRET_KEY=os.environ.get("PROXY_SECRET_KEY") or os.urandom(32),
    SESSION_COOKIE_NAME="adint_proxy",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=200 * 1024 * 1024,
)

init_tracing(app, "proxy", browser=True)

TIMEOUT = 30
INTERNAL_KEY = os.environ.get("INTERNAL_KEY", "dev-internal-key")

FORWARD_HEADERS = ("Content-Type", "Accept", "Accept-Language", "User-Agent")
RETURN_HEADERS = ("Content-Type", "Content-Disposition", "Cache-Control")


def current_user():
    return session.get("user")


def wants_json(path=None):
    path = path if path is not None else request.path
    return "/api/" in path or request.accept_mimetypes.best == "application/json"


def safe_next(target):
    """Only paths inside this site are valid redirect targets after the login."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        parts = urlsplit(target)
        if not parts.scheme and not parts.netloc:
            return target
    return None


def role_menu(user):
    """Menu of the user's role; a superuser gets the entries of every role."""
    if user.get("is_superuser"):
        return list(dict.fromkeys(entry for entries in MENU.values() for entry in entries))
    return MENU.get(user["role"], [])


def is_allowed(role, service, method, path, superuser=False):
    method = "GET" if method == "HEAD" else method
    rules = [rule for rules in ACCESS.values() for rule in rules] if superuser else ACCESS.get(role, [])
    for rule_service, pattern, methods in rules:
        if rule_service == service and (methods is None or method in methods) and re.fullmatch(pattern, path):
            return True
    return False


def error_page(status, title, message):
    if wants_json():
        return jsonify({"error": message}), status
    user = current_user()
    menu = role_menu(user) if user else []
    return render_template("error.html", title=title, message=message, user=user, menu=menu), status


def authenticate(login, password):
    """Ask the User service to validate the credentials. Returns (user dict, error message)."""
    try:
        r = logged_request("POST", USER_URL + "/api/login", "user", json={"login": login, "password": password},
                             headers={"X-Internal-Key": INTERNAL_KEY}, timeout=TIMEOUT)
    except requests.RequestException:
        return None, "The User service is not available, try again later."
    if r.status_code == 401:
        return None, "Invalid login or password."
    if r.status_code != 200:
        return None, "The User service could not validate the login."
    try:
        user = r.json()
    except ValueError:
        return None, "The User service could not validate the login."
    if user.get("role") not in ACCESS:
        return None, "Users with the role '%s' can not use this application." % user.get("role")
    return {key: user[key] for key in ("id", "login", "name", "role", "is_superuser")}, None


@app.route("/login", methods=["GET", "POST", "DELETE"])
def login():
    if request.method == "DELETE":
        abort(405)
    target = safe_next(request.values.get("next"))
    if request.method == "POST":
        user, error = authenticate(request.form.get("login", "").strip(), request.form.get("password", ""))
        if user is not None:
            session.clear()
            session["user"] = user
            g.log_resource = "users/" + user["id"]
            return redirect(target or url_for("home"))
        g.log_details = "login failed: " + request.form.get("login", "").strip()
        flash(error, "error")
        return render_template("login.html", next=target), 401
    if current_user() is not None:
        return redirect(target or url_for("home"))
    return render_template("login.html", next=target)


@app.route("/logout", methods=["GET", "POST", "DELETE"])
def logout():
    if request.method != "POST":
        abort(405)
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def home():
    user = current_user()
    if user is None:
        g.log_details = "authentication required"
        return redirect(url_for("login"))
    return render_template("home.html", user=user, menu=role_menu(user))


HTML_LINK = re.compile(r"""(\b(?:href|action|src)\s*=\s*)(["'])/(?!/)""", re.IGNORECASE)
HTML_NAV = re.compile(r"<nav\b.*?</nav>", re.IGNORECASE | re.DOTALL)
HTML_BODY = re.compile(r"<body\b[^>]*>", re.IGNORECASE)


def rewrite_html(text, service, user):
    """Make a page of a service work behind the proxy.

    Root-relative links get the service prefix, the service's own menu is replaced
    by the menu of the user's role.
    """
    text = HTML_LINK.sub(lambda m: "%s%s/%s/" % (m.group(1), m.group(2), service), text)
    text = HTML_NAV.sub("", text)
    bar = render_template("bar.html", user=user, menu=role_menu(user))
    if HTML_BODY.search(text):
        return HTML_BODY.sub(lambda m: m.group(0) + bar, text, count=1)
    return bar + text


def rewrite_location(location, service):
    parts = urlsplit(location)
    base = urlsplit(SERVICES[service])
    if parts.scheme or parts.netloc:
        if parts.netloc != base.netloc:
            return location
        location = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    if location.startswith("/") and not location.startswith("//"):
        return "/%s%s" % (service, location)
    return location


def scope_cookie(cookie, service):
    """Cookies of a service (flash messages) are only sent back to that service's prefix."""
    cookie = re.sub(r";\s*Path=[^;]*", "", cookie, flags=re.IGNORECASE)
    return "%s; Path=/%s" % (cookie, service)


def user_lookup(params):
    try:
        response = logged_request("GET", USER_URL + "/api/users", "user", params=params, headers={"X-Internal-Key": INTERNAL_KEY}, timeout=TIMEOUT,
                                    allow_redirects=False)
        if response.status_code != 200:
            raise ValueError("The user service could not validate the request")
        users = response.json()
        if not isinstance(users, list):
            raise ValueError("The user service could not validate the request")
        return users
    except (requests.RequestException, requests.exceptions.JSONDecodeError):
        raise ValueError("The user service is not available")


def rebuilt_body(exclude=()):
    data = [(key, value) for key, value in request.form.items(multi=True) if key not in exclude]
    files = [(key, (file.filename, file.stream, file.mimetype))
             for key, file in request.files.items(multi=True) if key not in exclude]
    return data, files


def validate_enrollment():
    file = request.files.get("file")
    if not file or not file.filename:
        raise ValueError("Choose a CSV file.")
    try:
        reader = csv.DictReader(io.StringIO(file.read().decode("utf-8-sig")))
        reader.fieldnames = [(field or "").strip().lower() for field in reader.fieldnames or []]
        if "student_number" not in reader.fieldnames:
            raise ValueError("Missing CSV column: student_number")
        numbers, errors = [], []
        for line, row in enumerate(reader, 2):
            value = (row.get("student_number") or "").strip()
            if not value.isdecimal() or not 0 < int(value) <= 2147483647:
                errors.append("line %d: invalid student number '%s'" % (line, value))
            else:
                numbers.append(int(value))
    except (UnicodeDecodeError, csv.Error):
        raise ValueError("File must be a readable UTF-8 CSV.")
    students = {}
    distinct = list(dict.fromkeys(numbers))
    for offset in range(0, len(distinct), 500):
        for user in user_lookup({"student_numbers": ",".join(map(str, distinct[offset:offset+500]))}):
            if user.get("role") == "student":
                students[user["student_number"]] = user
    errors.extend("Unknown student number: %d" % number for number in distinct if number not in students)
    if errors:
        raise ValueError("; ".join(errors[:20]))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["student_id", "student_number"])
    for number in distinct:
        writer.writerow([students[number]["id"], number])
    data, files = rebuilt_body(exclude=("file",))
    files.append(("file", ("students.csv", output.getvalue().encode("utf-8"), "text/csv")))
    return data, files


def validate_professor():
    login = request.form.get("professor_login", "").strip().lower()
    users = user_lookup({"login": login}) if login else []
    if not users:
        raise ValueError("Unknown professor login")
    professor = users[0]
    if professor.get("role") != "professor":
        raise ValueError("That user is not a professor")
    data, files = rebuilt_body(exclude=("professor_login", "professor_id", "professor_name"))
    data.extend([("professor_id", professor["id"]), ("professor_name", professor["name"])])
    return data, files


VALIDATOR_FUNCTIONS = {"enrollment": validate_enrollment, "professor": validate_professor}


@app.route("/api/professors", methods=["GET", "POST", "DELETE"])
def professors():
    """Professors for the assignment form (Correction can not ask the User service itself)."""
    if request.method != "GET":
        abort(405)
    user = current_user()
    if user is None:
        g.log_details = "authentication required"
        return jsonify({"error": "authentication required"}), 401
    if user["role"] != "administrator":
        g.log_details = "forbidden"
        return jsonify({"error": "only administrators can list professors"}), 403
    try:
        users = user_lookup({"role": "professor"})
    except ValueError:
        return jsonify({"error": "The user service is not available"}), 502
    users.sort(key=lambda professor: professor.get("name", "").lower())
    return jsonify([{"login": professor["login"], "name": professor["name"]} for professor in users])


@app.route("/<service>/", defaults={"path": ""}, methods=["GET", "POST", "DELETE"])
@app.route("/<service>/<path:path>", methods=["GET", "POST", "DELETE"])
def forward(service, path):
    if service not in SERVICES:
        return error_page(404, "Not found", "There is nothing here.")
    user = current_user()
    if user is None:
        g.log_details = "authentication required"
        if wants_json():
            return jsonify({"error": "authentication required"}), 401
        return redirect(url_for("login", next=request.full_path.rstrip("?")))

    service_path = "/" + path
    if not is_allowed(user["role"], service, request.method, service_path, user.get("is_superuser")):
        g.log_details = "role %s denied service %s path %s" % (user["role"], service, service_path)
        return error_page(403, "Forbidden", "Your role does not have access to this page.")

    params = request.args.items(multi=True)
    if user["role"] == "student" and service == "admin" and service_path == "/students":
        params = [("student_id", user["id"])]

    data, files = request.get_data(), None
    rebuilt = False
    for rule_service, pattern, method, validator in VALIDATORS:
        if rule_service == service and request.method == method and re.fullmatch(pattern, service_path):
            try:
                data, files = VALIDATOR_FUNCTIONS[validator]()
            except ValueError as error:
                return error_page(400, "Invalid request", str(error))
            rebuilt = True
            break

    headers = {h: request.headers[h] for h in FORWARD_HEADERS if h in request.headers}
    if rebuilt:
        headers.pop("Content-Type", None)
    headers.update({
        "X-Internal-Key": INTERNAL_KEY,
        "X-User-Id": str(user["id"]),
        "X-User-Role": user["role"],
        "X-User-Name": quote(user["name"]),
        "X-Forwarded-For": request.remote_addr or "",
        "Accept-Encoding": "identity",
    })
    cookies = {k: v for k, v in request.cookies.items() if k != app.config["SESSION_COOKIE_NAME"]}

    timeout = TIMEOUT
    for rule_service, pattern, methods in SLOW:
        if rule_service == service and request.method in methods and re.fullmatch(pattern, service_path):
            timeout = SLOW_TIMEOUT
            break

    try:
        upstream = logged_request(
            request.method,
            SERVICES[service] + service_path,
            service,
            params=list(params),
            data=data,
            files=files,
            headers=headers,
            cookies=cookies,
            allow_redirects=False,
            timeout=timeout,
        )
    except requests.RequestException:
        g.log_details = "The %s service is not available" % service
        return error_page(502, "Service unavailable", "The %s service is not available, try again later." % service)


    body = upstream.content
    content_type = upstream.headers.get("Content-Type", "")
    if content_type.lower().startswith("text/html"):
        encoding = upstream.encoding if "charset" in content_type.lower() else "utf-8"
        body = rewrite_html(body.decode(encoding or "utf-8", errors="replace"), service, user)

    response = Response(body, status=upstream.status_code)
    for name in RETURN_HEADERS:
        if name in upstream.headers:
            response.headers[name] = upstream.headers[name]
    if "Location" in upstream.headers:
        response.headers["Location"] = rewrite_location(upstream.headers["Location"], service)
    for cookie in upstream.raw.headers.getlist("Set-Cookie"):
        response.headers.add("Set-Cookie", scope_cookie(cookie, service))
    return response


@app.errorhandler(404)
def not_found(_):
    return error_page(404, "Not found", "There is nothing here.")


@app.errorhandler(413)
def too_large(_):
    return error_page(413, "File too large", "The file is too large (limit: 200 MB).")


@app.errorhandler(405)
def bad_method(_):
    return error_page(405, "Method not allowed", "This page does not accept that kind of request.")


if __name__ == "__main__":
    if INTERNAL_KEY == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=8000, debug=os.environ.get("FLASK_DEBUG") == "1")
