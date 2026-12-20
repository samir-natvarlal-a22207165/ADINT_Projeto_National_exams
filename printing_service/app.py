import functools
import io
import os
import sys
import time
from datetime import datetime

from flask import Flask, g, jsonify, redirect, render_template, request, send_file, url_for
from flask_xmlrpcre.xmlrpcre import Fault, XMLRPCHandler

import tracing

from models import PrintJob, ResolutionSheet, db, utc_now
from pdf_utils import build_resolution_pdf
from utils import UUIDConverter, parse_uuid

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
TEMPLATE_PDF = os.path.join(BASE_DIR, "Exam-template.pdf")
app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config["SECRET_KEY"] = os.urandom(32)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "printing.sqlite")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
tracing.init_tracing(app, "printing")
db.init_app(app)
with app.app_context():
    db.create_all()
handler = XMLRPCHandler("api")
handler.connect(app, "/api")


def logged_call(function):
    """XML-RPC function that also writes Printing's own log record of the call."""
    @functools.wraps(function)
    def wrapper(*args):
        status, details = 200, ""
        try:
            return function(*args)
        except Exception as error:
            status, details = 500, str(error)
            raise
        finally:
            exam_uuid = tracing.valid_uuid(args[0] if args else None)
            record = tracing.hop_record("printing", request.url_root, "XML-RPC", function.__name__,
                                        g.started_at, int((time.perf_counter() - g.started_clock) * 1000), status,
                                        resource="exams/" + exam_uuid if exam_uuid else None, details=details,
                                        client="admin", client_addr=request.remote_addr)
            record["server"] = "printing"
            tracing.post_record(record)
    return wrapper


@handler.register
@logged_call
def print_resolution_sheets(exam_id, course, date, n_students, ordered_by):
    return create_print_job(exam_id, course, date, n_students, ordered_by)


@handler.register
@logged_call
def exam_sheets(exam_id):
    """Sheet ids of a printed exam, in the order they appear in the PDF."""
    if not isinstance(exam_id, str):
        raise Fault(6, "wrong argument types: expected (str)")
    try:
        exam_id = parse_uuid(exam_id, "exam_id")
    except ValueError as error:
        raise Fault(6, str(error))
    job = db.session.get(PrintJob, exam_id)
    if job is None:
        raise Fault(7, "exam %s was not printed" % exam_id)
    return [sheet.id for sheet in job.sheets]


def create_print_job(exam_id, course, date, n_students, ordered_by):
    if not (isinstance(exam_id, str) and isinstance(course, str) and isinstance(date, str)
            and type(n_students) is int and isinstance(ordered_by, str)):
        raise Fault(6, "wrong argument types: expected (str, str, str, int, str)")
    try:
        exam_id = parse_uuid(exam_id, "exam_id")
    except ValueError as error:
        raise Fault(6, str(error))
    if n_students <= 0:
        raise Fault(1, "n_students must be positive")
    if db.session.get(PrintJob, exam_id) is not None:
        raise Fault(2, "exam %s was already printed" % exam_id)
    try:
        exam_date = datetime.strptime(date, "%Y-%m-%d").date()
        if exam_date.isoformat() != date:
            raise ValueError
    except ValueError:
        raise Fault(3, "date must be in the format YYYY-MM-DD")
    if ordered_by:
        try:
            ordered_by = parse_uuid(ordered_by, "ordered_by")
        except ValueError as error:
            raise Fault(5, str(error))
    now = utc_now()
    filename = "exam-%s_%s_user-%s.pdf" % (exam_id, now.strftime("%Y%m%d-%H%M%S"), ordered_by or "unknown")
    job = PrintJob(exam_id=exam_id, course=course, date=exam_date, created_at=now,
                   filename=filename, pdf_file=b"")
    for number in range(1, n_students + 1):
        job.sheets.append(ResolutionSheet(sheet_number=number))
    try:
        job.pdf_file = build_resolution_pdf(TEMPLATE_PDF, [sheet.id for sheet in job.sheets], course, date)
    except Exception as error:
        db.session.rollback()
        raise Fault(4, "could not build the resolution sheets: %s" % error)
    db.session.add(job)
    db.session.commit()
    return {"exam_id": exam_id, "n_sheets": n_students}


@app.route("/")
def index():
    return redirect(url_for("list_exams"))


@app.route("/exams")
def list_exams():
    return render_template("exams.html", jobs=PrintJob.query.order_by(PrintJob.date, PrintJob.exam_id).all())


@app.route("/exams/<uuid:exam_id>/sheets")
def list_sheets(exam_id):
    return render_template("sheets.html", job=PrintJob.query.filter_by(exam_id=exam_id).first_or_404())


@app.route("/exams/<uuid:exam_id>/sheets.pdf")
def download_sheets(exam_id):
    job = PrintJob.query.filter_by(exam_id=exam_id).first_or_404()
    return send_file(io.BytesIO(job.pdf_file), mimetype="application/pdf", download_name=job.filename)


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return error


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5003, debug=os.environ.get("FLASK_DEBUG") == "1")
