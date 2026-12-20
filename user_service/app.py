"""user pages and api; USER_SECRET_KEY defaults to a random key at startup."""
import os
import sys
import re
from urllib.parse import urlsplit

from flask import Flask, flash, g, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy.exc import IntegrityError

from models import ROLES, Administrator, Invigilator, Professor, Student, User, db
from tracing import init_tracing
from utils import UUIDConverter, parse_positive_int, parse_uuid, read_csv_upload

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config["SECRET_KEY"] = os.environ.get("USER_SECRET_KEY") or os.urandom(32)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "users.sqlite")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
init_tracing(app, "user", browser=True)
db.init_app(app)
with app.app_context():
    db.create_all()

USER_CLASSES = dict(zip(ROLES, (Administrator, Professor, Student, Invigilator)))


def normalize_login(raw):
    login = (raw or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,40}", login):
        raise ValueError("login must have 3–40 letters, digits, dots, underscores or hyphens")
    return login


def build_user(fields):
    name = (fields.get("name") or "").strip()
    if not name:
        raise ValueError("name is required")
    password = fields.get("password")
    if not password:
        raise ValueError("password is required")
    role = (fields.get("role") or "").strip().lower()
    if role not in ROLES:
        raise ValueError("role must be one of: " + ", ".join(ROLES))
    number = parse_positive_int(fields.get("student_number"), "student number", required=False)
    if number is not None and role != "student":
        raise ValueError("student number is only allowed for a student")
    raw_login = (fields.get("login") or "").strip()
    login = normalize_login(raw_login or (str(number) if role == "student" and number else ""))
    if User.query.filter_by(login=login).first():
        raise ValueError("login already exists")
    if number is not None and User.query.filter_by(student_number=number).first():
        raise ValueError("student number already exists")
    flag = str(fields.get("is_superuser") or "").strip().lower()
    if flag not in ("", "true", "false", "1", "0", "yes", "no"):
        raise ValueError("is_superuser must be true/false, 1/0 or yes/no")
    user = USER_CLASSES[role](login=login, name=name, student_number=number,
                              is_superuser=flag in ("true", "1", "yes"))
    user.set_password(password)
    return user


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        parts = urlsplit(target)
        if not parts.scheme and not parts.netloc:
            return target
    return None


@app.before_request
def require_superuser():
    g.current_user = db.session.get(User, session["user_id"]) if session.get("user_id") else None
    if request.path.startswith("/api/") or request.endpoint in ("login", "logout"):
        return None
    if g.current_user is None or not g.current_user.is_superuser:
        session.clear()
        return redirect(url_for("login", next=request.full_path.rstrip("?")))


@app.context_processor
def template_user():
    return {"current_user": g.get("current_user")}


@app.route("/login", methods=["GET", "POST"])
def login():
    target = safe_next(request.values.get("next"))
    if request.method == "POST":
        typed = request.form.get("login", "").strip()
        user = User.query.filter_by(login=typed.lower()).first()
        if user is None or not user.check_password(request.form.get("password", "")):
            g.log_details = "login failed: " + typed
            flash("Invalid login or password.", "error")
            return render_template("login.html", next=target), 401
        if not user.is_superuser:
            g.log_details = "not a superuser: " + typed
            flash("This area is only for superusers.", "error")
            return render_template("login.html", next=target), 403
        session.clear()
        session["user_id"] = user.id
        g.log_resource = "users/" + user.id
        return redirect(target or url_for("list_users"))
    return render_template("login.html", next=target)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return redirect(url_for("list_users"))


@app.route("/users")
def list_users():
    role = request.args.get("role")
    query = User.query.order_by(User.name)
    if role in ROLES:
        query = query.filter_by(role=role)
    return render_template("users.html", users=query.all(), roles=ROLES, selected=role)


@app.route("/users/add", methods=["GET", "POST"])
def add_user():
    if request.method == "POST":
        try:
            user = build_user(request.form)
            db.session.add(user)
            db.session.commit()
        except (ValueError, IntegrityError) as error:
            db.session.rollback()
            flash(str(error) if isinstance(error, ValueError) else "login or student number already exists", "error")
        else:
            flash("User %s (%s) added." % (user.login, user.name), "ok")
            return redirect(url_for("list_users"))
    return render_template("add_user.html", roles=ROLES)


@app.route("/users/bulk", methods=["GET", "POST"])
def bulk_add_users():
    if request.method == "POST":
        try:
            reader = read_csv_upload(request.files.get("file"))
            missing = {"name", "login", "password", "role"} - set(reader.fieldnames)
            if missing:
                raise ValueError("Missing CSV column(s): " + ", ".join(sorted(missing)))
        except ValueError as error:
            flash(str(error), "error")
        else:
            added, errors = 0, []
            for line_no, row in enumerate(reader, start=2):
                try:
                    with db.session.begin_nested():
                        db.session.add(build_user(row))
                    added += 1
                except (ValueError, IntegrityError) as error:
                    text = str(error) if isinstance(error, ValueError) else "login or student number already exists"
                    errors.append("line %d: %s" % (line_no, text))
            db.session.commit()
            return render_template("bulk_add.html", roles=ROLES, added=added, errors=errors)
    return render_template("bulk_add.html", roles=ROLES)


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) and data[key] for key in ("login", "password")):
        return jsonify(error="login and password are required"), 400
    user = User.query.filter_by(login=data["login"].strip().lower()).first()
    if user is None or not user.check_password(data["password"]):
        return jsonify(error="invalid credentials"), 401
    return jsonify(user.to_dict())


@app.route("/api/users")
def api_users():
    query = User.query.order_by(User.name)
    try:
        if "role" in request.args:
            role = request.args["role"].strip().lower()
            if role not in ROLES:
                raise ValueError("invalid role")
            query = query.filter_by(role=role)
        if "login" in request.args:
            query = query.filter_by(login=request.args["login"].strip().lower())
        if "student_number" in request.args:
            query = query.filter_by(student_number=parse_positive_int(request.args["student_number"], "student_number"))
        for field, column, parser in (("ids", User.id, parse_uuid),
                                       ("student_numbers", User.student_number, parse_positive_int)):
            if field in request.args:
                values = request.args[field].split(",")
                if len(values) > 500:
                    raise ValueError(field + " accepts at most 500 values")
                query = query.filter(column.in_([parser(value, field) for value in values]))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify([user.to_dict() for user in query.all()])


@app.route("/api/users/<uuid:user_id>")
def api_user(user_id):
    user = db.session.get(User, user_id)
    return (jsonify(user.to_dict()) if user else (jsonify(error="not found"), 404))


@app.route("/api/users/by-student-number/<int:number>")
def api_user_by_student_number(number):
    try:
        parse_positive_int(str(number), "student_number")
    except ValueError as error:
        return jsonify(error=str(error)), 400
    user = User.query.filter_by(student_number=number).first()
    return (jsonify(user.to_dict()) if user else (jsonify(error="not found"), 404))


@app.route("/api/users/by-login/<login>")
def api_user_by_login(login):
    user = User.query.filter_by(login=login.strip().lower()).first()
    return (jsonify(user.to_dict()) if user else (jsonify(error="not found"), 404))


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return error


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5001, debug=os.environ.get("FLASK_DEBUG") == "1")
