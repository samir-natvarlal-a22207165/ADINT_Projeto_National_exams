import csv
import io
import os
import re
from urllib.parse import quote, urlsplit

import requests
from flask import Flask, Response, flash, jsonify, redirect, render_template, request, session, url_for

from config import ACCESS, LOG_URL, MENU, SERVICES, USER_URL, VALIDATORS

app = Flask(__name__, static_folder=None)
app.config.update(
    SECRET_KEY=os.environ.get("PROXY_SECRET_KEY") or os.urandom(32),
    SESSION_COOKIE_NAME="adint_proxy",  # services have their own "session" cookie
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",  # browsers do not send it on cross-site POSTs
    MAX_CONTENT_LENGTH=200 * 1024 * 1024,  # scans can be large (same limit as the Correction service)
)

TIMEOUT = 30
INTERNAL_KEY = os.environ.get("INTERNAL_KEY", "dev-internal-key")

# Only these request headers reach the services. Everything else (in particular any
# X-User-* sent by the browser) is dropped, so an identity can not be faked.
FORWARD_HEADERS = ("Content-Type", "Accept", "Accept-Language", "User-Agent")
# and only these come back
RETURN_HEADERS = ("Content-Type", "Content-Disposition", "Cache-Control")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def current_user():
    return session.get("user")


def wants_json(path=None):
    path = path if path is not None else request.path
    return "/api/" in path or request.accept_mimetypes.best == "application/json"


def safe_next(target):
    """Only paths inside this site are valid redirect targets after the login."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def log_event(endpoint, server, user=None, resource=None):
    """Tell the Log service about a request done by the proxy (part 2, step F).

    Disabled while LOG_URL is empty. A Log service failure never breaks a request.
    """
    if not LOG_URL:
        return
    try:
        requests.post(
            LOG_URL + "/api/logs",
            json={
                "client": request.remote_addr,
                "server": server,
                "endpoint": endpoint,
                "user": user["id"] if user else None,
                "resource": resource,
            },
            timeout=1,
        )
    except requests.RequestException:
        pass


def is_allowed(role, service, method, path):
    method = "GET" if method == "HEAD" else method
    for rule_service, pattern, methods in ACCESS.get(role, []):
        if rule_service == service and (methods is None or method in methods) and re.fullmatch(pattern, path):
            return True
    return False


def error_page(status, title, message):
    if wants_json():
        return jsonify({"error": message}), status
    user = current_user()
    menu = MENU.get(user["role"], []) if user else []
    return render_template("error.html", title=title, message=message, user=user, menu=menu), status


def authenticate(login, password):
    """Ask the User service to validate the credentials. Returns (user dict, error message)."""
    try:
        r = requests.request("POST", USER_URL + "/api/login", json={"login": login, "password": password},
                             headers={"X-Internal-Key": INTERNAL_KEY}, timeout=TIMEOUT)
    except requests.RequestException:
        return None, "The User service is not available, try again later."
    if r.status_code == 401:
        return None, "Invalid login or password."
    if r.status_code != 200:
        return None, "The User service could not validate the login."
    user = r.json()
    if user.get("role") not in ACCESS:
        return None, "Users with the role '%s' can not use this application." % user.get("role")
    return {key: user[key] for key in ("id", "login", "name", "role", "is_superuser")}, None


# ---------------------------------------------------------------------------
# login / logout / home
# ---------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    target = safe_next(request.values.get("next"))
    if request.method == "POST":
        user, error = authenticate(request.form.get("login", "").strip(), request.form.get("password", ""))
        if user is not None:
            session.clear()  # new session after a login
            session["user"] = user
            log_event("/login", "user_service", user, "users/%s" % user["id"])
            return redirect(target or url_for("home"))
        flash(error, "error")
        return render_template("login.html", next=target), 401
    if current_user() is not None:
        return redirect(target or url_for("home"))
    return render_template("login.html", next=target)


@app.route("/logout", methods=["POST"])
def logout():
    log_event("/logout", "proxy", current_user())
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def home():
    user = current_user()
    if user is None:
        return redirect(url_for("login"))
    return render_template("home.html", user=user, menu=MENU.get(user["role"], []))


# ---------------------------------------------------------------------------
# forwarding
# ---------------------------------------------------------------------------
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
    bar = render_template("bar.html", user=user, menu=MENU.get(user["role"], []))
    if HTML_BODY.search(text):
        return HTML_BODY.sub(lambda m: m.group(0) + bar, text, count=1)
    return bar + text


def rewrite_location(location, service):
    parts = urlsplit(location)
    base = urlsplit(SERVICES[service])
    if parts.scheme or parts.netloc:
        if parts.netloc != base.netloc:
            return location  # another site, leave it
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
        response = requests.request("GET", USER_URL + "/api/users", params=params, headers={"X-Internal-Key": INTERNAL_KEY}, timeout=TIMEOUT,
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


@app.route("/<service>/", defaults={"path": ""}, methods=["GET", "POST"])
@app.route("/<service>/<path:path>", methods=["GET", "POST"])
def forward(service, path):
    if service not in SERVICES:
        return error_page(404, "Not found", "There is nothing here.")
    user = current_user()
    if user is None:
        if wants_json():
            return jsonify({"error": "authentication required"}), 401
        return redirect(url_for("login", next=request.full_path.rstrip("?")))

    service_path = "/" + path
    if not is_allowed(user["role"], service, request.method, service_path):
        log_event(request.path, service, user, "denied")
        return error_page(403, "Forbidden", "Your role does not have access to this page.")

    params = request.args.items(multi=True)
    if user["role"] == "student" and service == "admin" and service_path == "/students":
        # a student only sees their own enrollments
        params = [("student_id", user["id"])]

    data, files = request.get_data(), None
    rebuilt = False
    for rule_service, pattern, method, validator in VALIDATORS:
        if rule_service == service and request.method == method and re.fullmatch(pattern, service_path):
            try:
                data, files = globals()[validator]()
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
        "Accept-Encoding": "identity",  # the proxy has to read the HTML
    })
    # the proxy's own cookie never goes to a service
    cookies = {k: v for k, v in request.cookies.items() if k != app.config["SESSION_COOKIE_NAME"]}

    try:
        upstream = requests.request(
            request.method,
            SERVICES[service] + service_path,
            params=list(params),
            data=data,
            files=files,
            headers=headers,
            cookies=cookies,
            allow_redirects=False,  # redirects must go through the proxy too
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        log_event(request.path, service, user, "unavailable")
        return error_page(502, "Service unavailable", "The %s service is not available, try again later." % service)

    log_event(request.path, service, user)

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
    # 8000 and not 5000: on macOS port 5000 is taken by AirPlay Receiver
    app.run(port=8000, debug=True)
