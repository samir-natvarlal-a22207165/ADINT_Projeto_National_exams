"""exam administration; printing, correction and presence default to local ports 5003, 5004 and 5006."""
import os
import sys
import xmlrpc.client
from datetime import date, datetime

import requests

from flask import Flask, flash, g, jsonify, redirect, render_template, request, url_for

from models import Enrollment, Exam, db
from tracing import init_tracing, logged_request, logged_xmlrpc, standard_headers
from utils import UUIDConverter, parse_positive_int, parse_uuid, read_csv_upload

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

PRINTING_URL = os.environ.get("PRINTING_URL", "http://127.0.0.1:5003").rstrip("/")
CORRECTION_URL = os.environ.get("CORRECTION_URL", "http://127.0.0.1:5004").rstrip("/")
PRESENCE_URL = os.environ.get("PRESENCE_URL", "http://127.0.0.1:5006").rstrip("/")

app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config["SECRET_KEY"] = os.urandom(32)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "admin.sqlite")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
init_tracing(app, "admin")
db.init_app(app)

with app.app_context():
    db.create_all()


@app.route("/")
def index():
    return redirect(url_for("list_exams"))


@app.route("/exams")
def list_exams():
    exams = db.session.query(Exam).order_by(Exam.date, Exam.id).all()
    return render_template("exams.html", exams=exams)


@app.route("/exams/schedule", methods=["GET", "POST"])
def schedule_exam():
    if request.method == "POST":
        course = (request.form.get("course") or "").strip()
        raw_date = (request.form.get("date") or "").strip()
        try:
            if not course:
                raise ValueError("course is required")
            try:
                exam_date = datetime.strptime(raw_date, "%Y-%m-%d").date()
            except ValueError:
                raise ValueError("date must be in the format YYYY-MM-DD")
            if exam_date < date.today():
                raise ValueError("date must not be in the past")
        except ValueError as e:
            flash(str(e), "error")
        else:
            exam = Exam(course=course, date=exam_date)
            db.session.add(exam)
            db.session.commit()
            flash("Exam %s (%s, %s) scheduled." % (exam.id, exam.course, exam.date), "ok")
            return redirect(url_for("list_exams"))
    return render_template("schedule_exam.html")


@app.route("/exams/<uuid:exam_id>/enroll", methods=["GET", "POST"])
def enroll_students(exam_id):
    exam = db.session.query(Exam).filter(Exam.id == exam_id).first_or_404()
    result = {}
    if request.method == "POST":
        if exam.printing_ordered:
            flash("Exam %s is locked: the printing was already ordered." % exam.id, "error")
            return render_template("enroll.html", exam=exam)
        try:
            reader = read_csv_upload(request.files.get("file"))
        except ValueError as e:
            flash(str(e), "error")
            return render_template("enroll.html", exam=exam)
        if not {"student_id", "student_number"}.issubset(reader.fieldnames):
            flash("Missing CSV columns: student_id, student_number", "error")
            return render_template("enroll.html", exam=exam)

        already = {e.student_id for e in exam.enrollments}
        added, duplicates, errors = 0, 0, []
        for line_no, row in enumerate(reader, start=2):
            try:
                student_id = parse_uuid(row.get("student_id"), "student_id")
                student_number = parse_positive_int(row.get("student_number"), "student_number")
            except ValueError as e:
                errors.append("line %d: %s" % (line_no, e))
                continue
            if student_id in already:
                duplicates += 1
                continue
            already.add(student_id)
            db.session.add(Enrollment(exam_id=exam.id, student_id=student_id, student_number=student_number))
            added += 1
        db.session.commit()
        result = {"added": added, "duplicates": duplicates, "errors": errors}
    return render_template("enroll.html", exam=exam, **result)


PRINTING_ALREADY_PRINTED = 2
PRINTING_NOT_PRINTED = 7
ORDERED_BY_UNKNOWN = ""


@app.route("/exams/<uuid:exam_id>/print", methods=["POST"])
def order_printing(exam_id):
    exam = db.session.query(Exam).filter(Exam.id == exam_id).first_or_404()
    n_students = len(exam.enrollments)

    if exam.printing_ordered:
        flash("Printing for exam %s was already ordered." % exam.id, "error")
    elif n_students == 0:
        flash("Enroll students before ordering the printing.", "error")
    else:
        try:
            url = PRINTING_URL.rstrip("/") + "/api"
            with xmlrpc.client.ServerProxy(url, headers=tuple(standard_headers().items())) as printing:
                reply = logged_xmlrpc("print_resolution_sheets", lambda: printing.print_resolution_sheets(
                    exam.id, exam.course, exam.date.isoformat(), n_students,
                    g.user_id or ORDERED_BY_UNKNOWN), resource="exams/" + exam.id)
        except xmlrpc.client.Fault as e:
            if e.faultCode == PRINTING_ALREADY_PRINTED:
                exam.printing_ordered = True
                db.session.commit()
                flash("Printing for exam %s had already been ordered." % exam.id, "ok")
            else:
                flash("Printing Service call failed: %s" % e.faultString, "error")
        except (OSError, xmlrpc.client.ProtocolError):
            flash("The printing service is not available, try again later.", "error")
        else:
            exam.printing_ordered = True
            db.session.commit()
            flash(
                "Printing ordered for exam %s: %s sheet(s)." % (exam.id, reply.get("n_sheets", n_students)),
                "ok",
            )
    return redirect(url_for("list_exams"))


@app.route("/students")
def enrollments():
    is_student = request.headers.get("X-User-Role") == "student"
    raw = request.headers.get("X-User-Id") if is_student else request.args.get("student_id")
    student_id = None
    if raw or is_student:
        try:
            student_id = parse_uuid(raw, "student identifier")
        except ValueError as error:
            if is_student:
                return "Invalid student identity", 403
            flash(str(error), "error")
    course = request.args.get("course") or None

    query = (
        db.session.query(Enrollment, Exam)
        .join(Exam, Enrollment.exam_id == Exam.id)
        .order_by(Exam.date, Exam.id, Enrollment.student_id)
    )
    if student_id is not None:
        query = query.filter(Enrollment.student_id == student_id)
    if course is not None:
        query = query.filter(Exam.course == course)

    students = db.session.query(Enrollment.student_id, Enrollment.student_number).distinct().order_by(Enrollment.student_number).all()
    course_query = db.session.query(Exam.course).distinct().order_by(Exam.course)
    if is_student:
        course_query = course_query.join(Enrollment, Enrollment.exam_id == Exam.id).filter(Enrollment.student_id == student_id)
    courses = [c for (c,) in course_query]
    return render_template(
        "enrollments.html",
        rows=query.all(),
        students=students,
        courses=courses,
        is_student=is_student,
        student_id=student_id,
        course=course,
    )


@app.route("/exams/<uuid:exam_id>/students/<uuid:student_id>/unenroll", methods=["POST"])
def unenroll(exam_id, student_id):
    enrollment = db.session.query(Enrollment).filter(
        Enrollment.exam_id == exam_id, Enrollment.student_id == student_id
    ).first_or_404()
    if enrollment.exam.printing_ordered:
        flash("Exam %s is locked: the printing was already ordered." % exam_id, "error")
    else:
        db.session.delete(enrollment)
        db.session.commit()
        flash("Student %s unenrolled from exam %s." % (student_id, exam_id), "ok")
    return redirect(url_for("enrollments"))


@app.route("/api/exams")
def api_exams():
    return jsonify([e.to_dict() for e in db.session.query(Exam).order_by(Exam.id).all()])


@app.route("/api/exams/<uuid:exam_id>")
def api_exam(exam_id):
    exam = db.session.query(Exam).filter(Exam.id == exam_id).first()
    if exam is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(exam.to_dict())


@app.route("/api/students/<uuid:student_id>/exams")
def api_student_exams(student_id):
    enrollments = db.session.query(Enrollment).filter(Enrollment.student_id == student_id).all()
    exams = [exam.to_dict() for exam in sorted((e.exam for e in enrollments), key=lambda exam: (exam.date, exam.id))]
    number = enrollments[0].student_number if enrollments else None
    sheets = {}
    if number is not None:
        try:
            response = logged_request("GET", PRESENCE_URL + "/api/students/%d/sheets" % number, "presence")
            if response.status_code != 200:
                raise ValueError
            sheets = {entry["exam_id"]: entry["sheet_id"] for entry in response.json()["sheets"]}
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return jsonify(error="The presence service is not available"), 502
    for exam in exams:
        exam["sheet_id"] = sheets.get(exam["id"])
    return jsonify(student_number=number, exams=exams)


@app.route("/api/exams/<uuid:exam_id>/students/<int:student_number>")
def api_exam_student(exam_id, student_number):
    if db.session.query(Exam).filter(Exam.id == exam_id).first() is None:
        return jsonify(error="exam not found"), 404
    enrollment = db.session.query(Enrollment).filter(
        Enrollment.exam_id == exam_id, Enrollment.student_number == student_number
    ).first()
    if enrollment is None:
        return jsonify(error="student not enrolled"), 404
    return jsonify(student_id=enrollment.student_id, student_number=enrollment.student_number)


@app.route("/api/exams/<uuid:exam_id>/sheets")
def api_exam_sheets(exam_id):
    if db.session.query(Exam).filter(Exam.id == exam_id).first() is None:
        return jsonify(error="not found"), 404
    try:
        url = PRINTING_URL + "/api"
        with xmlrpc.client.ServerProxy(url, headers=tuple(standard_headers().items())) as printing:
            sheets = logged_xmlrpc("exam_sheets", lambda: printing.exam_sheets(exam_id),
                                   resource="exams/" + exam_id)
        if not isinstance(sheets, list):
            raise ValueError
        return jsonify(sheets)
    except xmlrpc.client.Fault as error:
        if error.faultCode == PRINTING_NOT_PRINTED:
            return jsonify(error="not found"), 404
    except (OSError, xmlrpc.client.ProtocolError, ValueError):
        pass
    return jsonify(error="The printing service is not available"), 502


def read_statistics(base_url, component, fields):
    try:
        response = logged_request("GET", base_url + "/api/exam-stats", component)
        if response.status_code != 200:
            return None
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("exams"), list):
            return None
        exams = {}
        for entry in data["exams"]:
            if not isinstance(entry, dict):
                return None
            exam_id = parse_uuid(entry.get("exam_id"), "exam_id")
            if any(type(entry.get(field)) is not int or entry[field] < 0 for field in fields):
                return None
            exams[exam_id] = entry
        return exams
    except (requests.RequestException, ValueError):
        return None


@app.route("/dashboard")
def dashboard():
    fields = ("pdfs_complete", "pdfs_incomplete", "sheets_received", "sheets_corrected")
    correction = read_statistics(CORRECTION_URL, "correction", fields)
    presence = read_statistics(PRESENCE_URL, "presence", ("attended",))
    unavailable = [name for name, result in (("correction", correction), ("presence", presence)) if result is None]
    rows = []
    for exam in db.session.query(Exam).order_by(Exam.date, Exam.id).all():
        row = {"exam": exam, "attended": "n/a", "pdfs_complete": "n/a", "pdfs_incomplete": "n/a", "corrected": "n/a"}
        if presence is not None:
            row["attended"] = presence.get(exam.id, {}).get("attended", 0)
        if correction is not None:
            stats = correction.get(exam.id, dict.fromkeys(fields, 0))
            row["pdfs_complete"], row["pdfs_incomplete"] = stats["pdfs_complete"], stats["pdfs_incomplete"]
            x, y = stats["sheets_corrected"], stats["sheets_received"]
            row["corrected"] = "%d / %d%s" % (x, y, " (complete)" if x == y and y > 0 else "")
        rows.append(row)
    return render_template("dashboard.html", rows=rows, unavailable=unavailable)


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return error


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5002, debug=os.environ.get("FLASK_DEBUG") == "1")
