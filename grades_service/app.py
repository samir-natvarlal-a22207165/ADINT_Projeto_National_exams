"""exam grades; ADMIN_URL, CORRECTION_URL and PRESENCE_URL default to local ports 5002, 5004 and 5006."""
import math
import os
import sys

import requests
from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, url_for

from models import MAX_GRADE_PER_QUESTION, QUESTIONS, ExamGrade, db
from tracing import init_tracing, logged_request
from utils import UUIDConverter

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ADMIN_URL = os.environ.get("ADMIN_URL", "http://127.0.0.1:5002").rstrip("/")
CORRECTION_URL = os.environ.get("CORRECTION_URL", "http://127.0.0.1:5004").rstrip("/")
PRESENCE_URL = os.environ.get("PRESENCE_URL", "http://127.0.0.1:5006").rstrip("/")

app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config["SECRET_KEY"] = os.urandom(32)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "grades.sqlite")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
init_tracing(app, "grades")
db.init_app(app)

with app.app_context():
    db.create_all()


def fetch(url, component):
    """GET another service. Raises ValueError if it does not answer with 200."""
    try:
        response = logged_request("GET", url, component)
    except requests.RequestException:
        raise ValueError("The %s service is not available" % component)
    if response.status_code != 200:
        raise ValueError("The %s service is not available" % component)
    return response


def student_exams():
    """(student number, enrolled exams) of the logged-in student, from the Admin service."""
    if g.user_role != "student" or g.user_id is None:
        abort(403)
    data = fetch(ADMIN_URL + "/api/students/%s/exams" % g.user_id, "admin").json()
    return data["student_number"], data["exams"]


def student_sheets(number):
    """{exam id: sheet id} registered by the invigilators, from the Presence service."""
    if number is None:
        return {}
    data = fetch(PRESENCE_URL + "/api/students/%d/sheets" % number, "presence").json()
    return {entry["exam_id"]: entry["sheet_id"] for entry in data["sheets"]}


def grade_of(exam_id, sheet_id):
    return ExamGrade.query.filter_by(exam_id=exam_id, sheet_id=sheet_id).first()


@app.route("/")
def index():
    return redirect(url_for("my_grades"))


@app.route("/grades")
def my_grades():
    rows, errors, sheets = [], [], None
    try:
        number, exams = student_exams()
    except (ValueError, KeyError, TypeError):
        return render_template("grades.html", rows=[], errors=["The admin service is not available"]), 502
    try:
        sheets = student_sheets(number)
    except (ValueError, KeyError, TypeError):
        errors.append("Exam attendance can not be read at the moment, so grades can not be shown.")
    for exam in exams:
        record, status = None, "Not available"
        if sheets is not None:
            sheet_id = sheets.get(exam["id"])
            if sheet_id is None:
                status = "No attendance registered"
            else:
                record = grade_of(exam["id"], sheet_id)
                if record is None or record.total is None:
                    record, status = None, "Waiting for correction"
                else:
                    status = "Corrected"
        rows.append({"exam": exam, "record": record, "status": status})
    return render_template("grades.html", rows=rows, errors=errors,
                           maximum=QUESTIONS * MAX_GRADE_PER_QUESTION)


@app.route("/exams/<uuid:exam_id>/scan.pdf")
def my_scan(exam_id):
    # the sheet comes from the student's identity, never from the URL
    try:
        number, _ = student_exams()
        sheet_id = student_sheets(number).get(exam_id)
        record = grade_of(exam_id, sheet_id) if sheet_id else None
        if record is None or record.total is None:
            abort(404)
        pdf = fetch(CORRECTION_URL + "/api/sheets/%s/exam.pdf" % record.sheet_id, "correction")
    except (ValueError, KeyError, TypeError):
        return "The exam can not be read at the moment, try again later.", 502
    return Response(pdf.content, mimetype="application/pdf",
                    headers={"Content-Disposition": "inline; filename=exam.pdf", "Cache-Control": "no-store"})


@app.route("/api/exams/<uuid:exam_id>/sheets/<uuid:sheet_id>/grades", methods=["PUT"])
def put_grades(exam_id, sheet_id):
    """Replace the grades of a sheet. Body: {"grades": {"1": 4.5, "2": null, "3": 0, "4": 5}}"""
    data = request.get_json(silent=True)
    grades = data.get("grades") if isinstance(data, dict) else None
    expected = [str(n) for n in range(1, QUESTIONS + 1)]
    if not isinstance(grades, dict) or sorted(grades) != expected:
        return jsonify(error="grades must have exactly the questions 1 to %d" % QUESTIONS), 400
    for value in grades.values():
        if value is not None and not (type(value) in (int, float) and math.isfinite(value)
                                      and 0 <= value <= MAX_GRADE_PER_QUESTION):
            return jsonify(error="each grade must be null or from 0 to %d" % MAX_GRADE_PER_QUESTION), 400
    record = ExamGrade.query.filter_by(sheet_id=sheet_id).first()
    if record is None:
        record = ExamGrade(exam_id=exam_id, sheet_id=sheet_id)
        db.session.add(record)
    elif record.exam_id != exam_id:
        return jsonify(error="that sheet belongs to another exam"), 409
    record.q1, record.q2, record.q3, record.q4 = (grades[n] for n in expected)
    db.session.commit()
    return jsonify(record.to_dict())


@app.route("/api/exams/<uuid:exam_id>/grades")
def api_exam_grades(exam_id):
    return jsonify([r.to_dict() for r in ExamGrade.query.filter_by(exam_id=exam_id).order_by(ExamGrade.sheet_id)])


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5005, debug=os.environ.get("FLASK_DEBUG") == "1")
