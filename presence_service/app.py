"""exam presence; the admin service defaults to local port 5002. The page is used through the proxy."""
import os
import sys
from datetime import datetime, timezone

import requests
from flask import Flask, g, jsonify, request
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from models import Attendance, db
from tracing import init_tracing, logged_request
from utils import MAX_INT, UUIDConverter, parse_uuid

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ADMIN_URL = os.environ.get("ADMIN_URL", "http://127.0.0.1:5002").rstrip("/")
ADMIN_DOWN = "The admin service is not available"

app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config["SECRET_KEY"] = os.urandom(32)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "presence.sqlite")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
init_tracing(app, "presence")
db.init_app(app)

with app.app_context():
    db.create_all()


class AdminUnavailable(Exception):
    pass


@app.errorhandler(AdminUnavailable)
def admin_unavailable(error):
    return jsonify(error=str(error) or ADMIN_DOWN), 502


def admin_get(path, expected=(200,)):
    """GET the admin service. Returns (status, json). Anything unexpected means the service is not available."""
    try:
        response = logged_request("GET", ADMIN_URL + path, "admin")
        data = response.json() if response.status_code in expected else None
    except (requests.RequestException, ValueError):
        raise AdminUnavailable
    if response.status_code not in expected:
        message = None
        if response.status_code == 502:
            try:
                message = response.json()["error"]
            except (ValueError, KeyError, TypeError):
                pass
        raise AdminUnavailable(message if isinstance(message, str) else "")
    return response.status_code, data


def error(message, status):
    return jsonify(error=message), status


@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/api/exams")
def api_exams():
    _, exams = admin_get("/api/exams")
    try:
        printed = [{"id": e["id"], "course": e["course"], "date": e["date"]} for e in exams if e.get("printing_ordered")]
    except (KeyError, TypeError, AttributeError):
        raise AdminUnavailable
    return jsonify(sorted(printed, key=lambda e: (e["date"], e["course"])))


@app.route("/api/exams/<uuid:exam_id>/attendances")
def api_attendances(exam_id):
    rows = db.session.query(Attendance).filter(Attendance.exam_id == exam_id).order_by(
        Attendance.registered_at.desc(), Attendance.id)
    return jsonify([row.to_dict() for row in rows])


def parse_number(value):
    if type(value) is int:
        number = value
    elif isinstance(value, str) and value.strip().isdecimal():
        number = int(value.strip())
    else:
        return None
    return number if 0 < number <= MAX_INT else None


def duplicate(exam_id, number, sheet_id):
    """409 response if the student or the sheet is already registered, else None."""
    registered = db.session.query(Attendance).filter(Attendance.exam_id == exam_id,
                                                     Attendance.student_number == number).first()
    if registered is not None:
        return error("Student %d is already registered in this exam" % number, 409)
    used = db.session.query(Attendance).filter(Attendance.sheet_id == sheet_id).first()
    if used is not None:
        return error("This sheet is already assigned to student %d" % used.student_number, 409)
    return None


@app.route("/api/exams/<uuid:exam_id>/attendances", methods=["POST"])
def register(exam_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "student_number" not in body or "sheet_id" not in body:
        return error("student_number and sheet_id are required", 400)
    number = parse_number(body["student_number"])
    if number is None:
        return error("student_number must be a positive integer up to %d" % MAX_INT, 400)
    try:
        # the QR code of a page holds "<sheet id>:<page>"; only the sheet id is kept
        raw_sheet = body["sheet_id"]
        if isinstance(raw_sheet, str):
            raw_sheet = raw_sheet.strip()
        if isinstance(raw_sheet, str) and ":" in raw_sheet:
            raw_sheet, page = raw_sheet.rsplit(":", 1)
            if not (page.isascii() and page.isdecimal()):
                raise ValueError
        sheet_id = parse_uuid(raw_sheet, "sheet_id")
    except ValueError:
        return error("The QR code is not a resolution sheet identifier", 400)
    refused = duplicate(exam_id, number, sheet_id)
    if refused:
        return refused

    status, exam = admin_get("/api/exams/%s" % exam_id, expected=(200, 404))
    if status == 404:
        return error("exam not found", 404)
    if not isinstance(exam, dict) or "printing_ordered" not in exam:
        raise AdminUnavailable
    if not exam["printing_ordered"]:
        return error("The sheets of this exam were not printed", 400)
    status, reply = admin_get("/api/exams/%s/students/%d" % (exam_id, number), expected=(200, 404))
    if status == 404:
        if isinstance(reply, dict) and reply.get("error") == "exam not found":
            return error("exam not found", 404)
        return error("Student %d is not enrolled in this exam" % number, 400)
    status, sheets = admin_get("/api/exams/%s/sheets" % exam_id, expected=(200, 404))
    if status == 404 or not isinstance(sheets, list) or sheet_id not in sheets:
        return error("This sheet does not belong to this exam", 400)

    attendance = Attendance(exam_id=exam_id, student_number=number, sheet_id=sheet_id, registered_by=g.user_id)
    db.session.add(attendance)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return duplicate(exam_id, number, sheet_id) or error("Could not register, try again", 409)
    return jsonify(attendance.to_dict()), 201


@app.route("/api/attendances/<uuid:attendance_id>", methods=["DELETE"])
def delete_attendance(attendance_id):
    attendance = db.session.query(Attendance).filter(Attendance.id == attendance_id).first()
    if attendance is None:
        return error("This registration was already removed.", 404)
    # meant for fixing mistakes during the exam: only by who registered it, and only on that day
    if g.user_id is None or attendance.registered_by != g.user_id:
        return error("Only the invigilator who registered this student can remove the registration", 403)
    if attendance.registered_at.date() != datetime.now(timezone.utc).date():
        return error("A registration can only be removed on the day it was made", 403)
    db.session.delete(attendance)
    db.session.commit()
    return "", 204


@app.route("/api/exam-stats")
def exam_stats():
    counts = db.session.query(Attendance.exam_id, func.count(Attendance.id)).group_by(Attendance.exam_id).all()
    return jsonify(exams=[{"exam_id": exam_id, "attended": attended} for exam_id, attended in sorted(counts)])


@app.route("/api/students/<int:student_number>/sheets")
def student_sheets(student_number):
    rows = db.session.query(Attendance).filter(Attendance.student_number == student_number).order_by(
        Attendance.registered_at)
    return jsonify(sheets=[{"exam_id": row.exam_id, "sheet_id": row.sheet_id} for row in rows])


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5006, debug=os.environ.get("FLASK_DEBUG") == "1")
