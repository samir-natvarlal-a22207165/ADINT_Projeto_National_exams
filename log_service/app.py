"""log storage; INTERNAL_KEY defaults to dev-internal-key, LOG_FILE to logs/adint.log."""
import hmac
import os
import sys
import threading
from datetime import datetime, timezone
from urllib.parse import unquote

from flask import Flask, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import false, func
from werkzeug.exceptions import HTTPException

from models import LogRecord, db
from utils import UUIDConverter, parse_positive_int, parse_uuid

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
COMPONENTS = {"browser", "proxy", "user", "admin", "printing", "correction", "grades", "presence", "log"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "XML-RPC"}
TEXT_FIELDS = ("timestamp", "trace_id", "client", "client_addr", "server", "method", "endpoint", "status",
               "user_id", "user_login", "resource", "duration_ms", "details")
FILE_LOCK = threading.Lock()
app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config.update(SECRET_KEY=os.urandom(32), SQLALCHEMY_DATABASE_URI="sqlite:///" + os.path.join(BASE_DIR, "log.sqlite"),
                  SQLALCHEMY_TRACK_MODIFICATIONS=False,
                  INTERNAL_KEY=os.environ.get("INTERNAL_KEY", "dev-internal-key"),
                  LOG_FILE=os.environ.get("LOG_FILE", os.path.join(BASE_DIR, "logs", "adint.log")))
db.init_app(app)
with app.app_context():
    db.create_all()


@app.before_request
def internal_key():
    if not hmac.compare_digest(request.headers.get("X-Internal-Key", "").encode(), app.config["INTERNAL_KEY"].encode()):
        return (jsonify(error="forbidden"), 403) if request.path.startswith("/api/") else ("Forbidden", 403)


def parse_record(data):
    if not isinstance(data, dict):
        raise ValueError("trace_id is required in a JSON object")
    values = {"trace_id": parse_uuid(data.get("trace_id"), "trace_id")}
    for field in ("client", "server", "method", "endpoint"):
        value = data.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(field + " is required")
        if field in ("client", "server") and value not in COMPONENTS:
            raise ValueError("invalid " + field)
        values[field] = value
    try:
        timestamp = datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00"))
        if timestamp.utcoffset() is None or timestamp.utcoffset().total_seconds() != 0:
            raise ValueError
        values["timestamp"] = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
    except (KeyError, AttributeError, TypeError, ValueError):
        raise ValueError("timestamp must be ISO 8601 UTC")
    for field in ("duration_ms", "status"):
        value = data.get(field, 0 if field == "duration_ms" else None)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(field + " must be a non-negative integer")
        if field == "duration_ms" and value is None:
            raise ValueError("duration_ms must be a non-negative integer")
        values[field] = value
    for field in ("client_addr", "resource", "details"):
        value = data.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(field + " must be text")
        values[field] = value or ("" if field == "details" else None)
    login = data.get("user_login")
    if login is not None and (not isinstance(login, str) or len(login.strip()) > 40):
        raise ValueError("user_login must be text of at most 40 characters")
    values["user_login"] = (login or "").strip().lower() or None
    values["user_id"] = parse_uuid(data["user_id"], "user_id") if data.get("user_id") is not None else None
    if values["client"] != "browser":
        values["client_addr"] = None
    return values


def append_line(record):
    values = []
    for field in TEXT_FIELDS:
        value = getattr(record, field)
        if field == "timestamp":
            value = value.isoformat() + "Z"
        values.append("-" if value is None or value == "" else str(value).replace("\t", " ").replace("\n", " ").replace("\r", " "))
    try:
        with FILE_LOCK:
            filename = app.config["LOG_FILE"]
            os.makedirs(os.path.dirname(os.path.abspath(filename)), exist_ok=True)
            with open(filename, "a", encoding="utf-8") as file:
                file.write("\t".join(values) + "\n")
    except (OSError, UnicodeError):
        pass


@app.route("/api/logs", methods=["POST"])
def create_record():
    try:
        record = LogRecord(**parse_record(request.get_json(silent=True)))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    db.session.add(record)
    db.session.commit()
    append_line(record)
    return jsonify(id=record.id), 201


@app.route("/")
def index():
    return redirect(url_for("logs"))


@app.context_processor
def my_identity():
    return {"my_id": request.headers.get("X-User-Id"), "my_name": unquote(request.headers.get("X-User-Name", ""))}


@app.route("/logs")
def logs():
    query = db.session.query(LogRecord)
    login = request.args.get("login", "").strip().lower()
    if login:
        query = query.filter(LogRecord.trace_id.in_(db.session.query(LogRecord.trace_id).filter(LogRecord.user_login == login)))
    try:
        page = parse_positive_int(request.args.get("page", "1"), "page")
        for field in ("trace_id", "user_id", "client", "server", "method", "status"):
            value = request.args.get(field)
            if value:
                if field in ("trace_id", "user_id"):
                    value = parse_uuid(value, field)
                elif field == "status":
                    value = parse_positive_int(value, field)
                elif (field in ("client", "server") and value not in COMPONENTS) or (field == "method" and value not in METHODS):
                    raise ValueError("invalid " + field)
                query = query.filter(getattr(LogRecord, field) == value)
    except ValueError as error:
        flash(str(error), "error")
        page, query = 1, query.filter(false())
    pagination = query.order_by(LogRecord.timestamp.desc(), LogRecord.id.desc()).paginate(page=page, per_page=100, error_out=False)
    return render_template("logs.html", records=pagination.items, pagination=pagination, fields=TEXT_FIELDS,
                           filtered=any(request.args.get(name) for name in ("login", "trace_id", "user_id", "client", "server", "method", "status")))


def trace_summary(trace_id, rows):
    components = sorted({value for row in rows for value in (row.client, row.server)} - {"browser"})
    browser = [row for row in rows if row.client == "browser"]
    return {"id": trace_id, "started": rows[0].timestamp, "count": len(rows), "components": components,
            "user_id": next((row.user_id for row in rows if row.user_id), None),
            "login": next((row.user_login for row in rows if row.user_login), None),
            "status": browser[-1].status if browser else None}


@app.route("/traces")
def traces():
    try:
        page = parse_positive_int(request.args.get("page", "1"), "page")
    except ValueError as error:
        flash(str(error), "error")
        page = 1
    grouped = db.session.query(LogRecord.trace_id, func.min(LogRecord.timestamp).label("started")).group_by(LogRecord.trace_id)
    pagination = grouped.order_by(func.min(LogRecord.timestamp).desc(), LogRecord.trace_id).paginate(page=page, per_page=50, error_out=False)
    summaries = []
    for trace_id, started in pagination.items:
        rows = db.session.query(LogRecord).filter(LogRecord.trace_id == trace_id).order_by(LogRecord.timestamp, LogRecord.id).all()
        summaries.append(trace_summary(trace_id, rows))
    return render_template("traces.html", traces=summaries, pagination=pagination)


@app.errorhandler(HTTPException)
def api_error(error):
    if request.path.startswith("/api/"):
        return jsonify(error=error.description), error.code
    return error


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return error


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5007, debug=os.environ.get("FLASK_DEBUG") == "1")
