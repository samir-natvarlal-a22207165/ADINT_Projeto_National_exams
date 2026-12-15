import io
import math
import os
from datetime import datetime

import requests

from flask import Flask, flash, redirect, render_template, request, send_file, url_for
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from models import MAX_GRADE_PER_QUESTION, ExamCorrectionPdf, ProfessorAssignment, QuestionCorrection, db
from pdf_utils import QUESTIONS, InvalidPdfError, ScanError, split_scan
from tracing import init_tracing, logged_request
from utils import UUIDConverter, parse_positive_int, parse_uuid

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ADMIN_URL = os.environ.get("ADMIN_URL", "http://127.0.0.1:5002").rstrip("/")

UPLOADER_PLACEHOLDER = "unknown"


app = Flask(__name__)
app.url_map.converters["uuid"] = UUIDConverter
app.config["SECRET_KEY"] = os.urandom(32)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(BASE_DIR, "correction.sqlite")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
init_tracing(app, "correction")
db.init_app(app)

with app.app_context():
    db.create_all()


@app.errorhandler(413)
def file_too_large(error):
    flash("The file is too large (limit: %d MB)." % (app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)), "error")
    return redirect(url_for("upload_scan"))


def admin_get(path):
    try:
        response = logged_request("GET", ADMIN_URL + path, "admin", timeout=30, allow_redirects=False)
        if response.status_code == 404:
            raise ValueError("exam does not exist")
        if response.status_code != 200:
            raise ValueError("The admin service is not available")
        return response.json()
    except (requests.RequestException, requests.exceptions.JSONDecodeError):
        raise ValueError("The admin service is not available")


def parse_exam(form):
    exam_id = parse_uuid(form.get("exam_id"), "exam identifier")
    exam = admin_get("/api/exams/" + exam_id)
    try:
        return exam_id, exam["course"], datetime.strptime(exam["date"], "%Y-%m-%d").date()
    except (KeyError, TypeError, ValueError):
        raise ValueError("The admin service is not available")


def assigned_professor(answer, assignments):
    """Label of the professor assigned to the question of an answer, or None."""
    for a in assignments:
        if a.question_number == answer.question_number and a.exam_id == answer.exam_id:
            return a.professor_label
    return None


@app.route("/")
def index():
    return redirect(url_for("assignments" if request.headers.get("X-User-Role") == "administrator" else "list_assigned"))


@app.route("/assignments", methods=["GET", "POST"])
def assignments():
    try:
        exams = admin_get("/api/exams")
        if not isinstance(exams, list):
            raise ValueError("The admin service is not available")
    except ValueError as error:
        flash(str(error), "error")
        exams = None
    if request.method == "POST" and exams is not None:
        try:
            exam_id, course, exam_date = parse_exam(request.form)
            question = parse_positive_int(request.form.get("question_number"), "question number")
            if question > QUESTIONS:
                raise ValueError("question number must be between 1 and %d" % QUESTIONS)
            professor_id = parse_uuid(request.form.get("professor_id"), "professor identifier")
            professor_name = (request.form.get("professor_name") or "").strip()
            if not professor_name:
                raise ValueError("professor name is required")
        except ValueError as error:
            flash(str(error), "error")
        else:
            assignment = ProfessorAssignment.query.filter_by(exam_id=exam_id, question_number=question).first()
            reassigned = assignment is not None
            if assignment is None:
                assignment = ProfessorAssignment(exam_id=exam_id, course=course, exam_date=exam_date,
                                                  question_number=question)
                db.session.add(assignment)
            assignment.course, assignment.exam_date = course, exam_date
            assignment.professor_id, assignment.professor_name = professor_id, professor_name
            db.session.commit()
            flash("Question %d of exam %s %s to %s." % (question, assignment.exam_label,
                  "reassigned" if reassigned else "assigned", assignment.professor_label), "ok")
            return redirect(url_for("assignments"))
    rows = ProfessorAssignment.query.order_by(ProfessorAssignment.exam_date, ProfessorAssignment.exam_id,
                                              ProfessorAssignment.question_number).all()
    return render_template("assignments.html", assignments=rows, questions=range(1, QUESTIONS + 1), exams=exams)


def read_upload(data):
    """Split a scan into sheets.

    Returns (sheets, warnings): sheets is a list of
    (sheet_id, [png_question_1 .. png_question_4]) and warnings lists the sheets
    that were skipped. Raises ScanError if the PDF is unusable.
    """
    warnings, sheets, seen = [], [], {}
    for position, value, pngs in split_scan(data):
        try:
            sheet_id = parse_uuid(value, "sheet identifier")
        except ValueError:
            warnings.append("Sheet %d of the PDF was skipped: its QR code ('%s') is not a sheet identifier."
                            % (position, value[:40]))
            continue
        if sheet_id in seen:
            warnings.append("Sheet %d of the PDF was skipped: sheet %s already appears as sheet %d of the same PDF."
                            % (position, sheet_id, seen[sheet_id]))
        else:
            seen[sheet_id] = position
            sheets.append((sheet_id, pngs))
    return sheets, warnings


def find_conflicts(sheets):
    """Sheets of an upload that were already uploaded before.

    Returns [(sheet_id, previous_pdf, graded_answers)] ordered by sheet.
    """
    sheet_ids = [sheet_id for sheet_id, _ in sheets]
    previous = {}
    for c in QuestionCorrection.query.filter(QuestionCorrection.sheet_id.in_(sheet_ids)).order_by(
        QuestionCorrection.sheet_id, QuestionCorrection.question_number
    ):
        entry = previous.setdefault(c.sheet_id, [c.pdf, 0])
        entry[1] += 1 if c.evaluated else 0
    return [(sheet_id, pdf, graded) for sheet_id, (pdf, graded) in sorted(previous.items())]


def save_sheets(pdf, sheets):
    """Create the question pages of an upload, replacing the ones of the same sheets."""
    sheet_ids = [sheet_id for sheet_id, _ in sheets]
    QuestionCorrection.query.filter(QuestionCorrection.sheet_id.in_(sheet_ids)).delete(
        synchronize_session=False
    )
    for sheet_id, pngs in sheets:
        for question, png in enumerate(pngs, start=1):
            pdf.corrections.append(
                QuestionCorrection(
                    exam_id=pdf.exam_id, course=pdf.course, exam_date=pdf.exam_date, sheet_id=sheet_id,
                    question_number=question, page_png=png,
                )
            )
    pdf.confirmed = True
    db.session.commit()


def stored_name(original):
    name = secure_filename(original or "") or "scan.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return "%s_user-%s_%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), UPLOADER_PLACEHOLDER, name)


@app.route("/upload", methods=["GET", "POST"])
def upload_scan():
    try:
        exams = admin_get("/api/exams")
        if not isinstance(exams, list):
            raise ValueError("The admin service is not available")
    except ValueError as error:
        flash(str(error), "error")
        exams = None
    if request.method == "POST" and exams is not None:
        file = request.files.get("file")
        try:
            if not file or not file.filename:
                raise InvalidPdfError("Choose a PDF file.")
            exam_id, course, exam_date = parse_exam(request.form)
            data = file.read()
            if not data:
                raise InvalidPdfError("The file is empty.")
            sheets, warnings = read_upload(data)
        except ValueError as e:
            flash(str(e), "error")
        else:
            for warning in warnings:
                flash(warning, "warning")
            if not sheets:
                flash("No sheet of the PDF could be used, nothing was saved.", "error")
            else:
                pdf = ExamCorrectionPdf(
                    exam_id=exam_id, course=course, exam_date=exam_date, filename=stored_name(file.filename), pdf_file=data
                )
                db.session.add(pdf)
                conflicts = find_conflicts(sheets)
                try:
                    if conflicts:
                        db.session.commit()
                        return redirect(url_for("confirm_upload", pdf_id=pdf.id))
                    save_sheets(pdf, sheets)
                except IntegrityError:
                    db.session.rollback()
                    flash("The sheets could not be saved, try again.", "error")
                else:
                    flash(
                        "Uploaded '%s' for exam %s: %d sheet(s), %d question page(s)."
                        % (pdf.filename, pdf.exam_label, len(sheets), len(sheets) * QUESTIONS),
                        "ok",
                    )
                    return redirect(url_for("upload_scan"))
    uploads = []
    for pdf in ExamCorrectionPdf.query.order_by(ExamCorrectionPdf.uploaded_at.desc(), ExamCorrectionPdf.id.desc()).all():
        pages = QuestionCorrection.query.filter(QuestionCorrection.pdf_id == pdf.id).count()
        uploads.append((pdf, pages // QUESTIONS))
    return render_template("upload.html", uploads=uploads, exams=exams)


@app.route("/uploads/<uuid:pdf_id>/confirm", methods=["GET", "POST"])
def confirm_upload(pdf_id):
    pdf = ExamCorrectionPdf.query.filter(ExamCorrectionPdf.id == pdf_id).first_or_404()
    if pdf.confirmed:
        flash("That upload was already confirmed.", "error")
        return redirect(url_for("upload_scan"))
    try:
        sheets, _ = read_upload(pdf.pdf_file)
    except ScanError as e:
        flash(str(e), "error")
        return redirect(url_for("upload_scan"))
    if request.method == "POST":
        try:
            save_sheets(pdf, sheets)
        except IntegrityError:
            db.session.rollback()
            flash("The sheets could not be saved, try again.", "error")
            return redirect(url_for("upload_scan"))
        flash("Sheets of '%s' replaced the previous ones." % pdf.filename, "ok")
        return redirect(url_for("upload_scan"))
    return render_template("confirm_overwrite.html", pdf=pdf, conflicts=find_conflicts(sheets))


@app.route("/uploads/<uuid:pdf_id>/cancel", methods=["POST"])
def cancel_upload(pdf_id):
    pdf = ExamCorrectionPdf.query.filter(ExamCorrectionPdf.id == pdf_id).first_or_404()
    if not pdf.confirmed:
        db.session.delete(pdf)
        db.session.commit()
        flash("Upload cancelled, nothing was replaced.", "ok")
    return redirect(url_for("upload_scan"))


@app.route("/uploads/<uuid:pdf_id>/original.pdf")
def upload_original(pdf_id):
    pdf = ExamCorrectionPdf.query.filter(ExamCorrectionPdf.id == pdf_id).first_or_404()
    return send_file(io.BytesIO(pdf.pdf_file), mimetype="application/pdf", download_name=pdf.filename)


@app.route("/corrections")
def list_assigned():
    owners = ProfessorAssignment.query.all()
    rows = []
    for c in QuestionCorrection.query.order_by(
        QuestionCorrection.exam_id, QuestionCorrection.course, QuestionCorrection.question_number, QuestionCorrection.id
    ).all():
        rows.append((c, assigned_professor(c, owners)))
    return render_template("corrections.html", rows=rows)


@app.route("/corrections/<uuid:correction_id>", methods=["GET", "POST"])
def correct(correction_id):
    c = QuestionCorrection.query.filter(QuestionCorrection.id == correction_id).first_or_404()
    if request.method == "POST":
        raw = (request.form.get("grade") or "").strip().replace(",", ".")
        try:
            grade = float(raw)
            if not (math.isfinite(grade) and 0 <= grade <= MAX_GRADE_PER_QUESTION):
                raise ValueError
        except ValueError:
            flash("Grade must be a number from 0 to %s." % MAX_GRADE_PER_QUESTION + "", "error")
        else:
            c.grade = grade
            c.evaluated = True
            db.session.commit()
            flash("Grade %g saved for answer %s (question %d)." % (grade, c.id, c.question_number), "ok")
            return redirect(url_for("list_assigned"))
    owner = assigned_professor(c, ProfessorAssignment.query.all())
    return render_template("correct.html", c=c, owner=owner)


@app.route("/corrections/<uuid:correction_id>/image.png")
def correction_image(correction_id):
    c = QuestionCorrection.query.filter(QuestionCorrection.id == correction_id).first_or_404()
    return send_file(io.BytesIO(c.page_png), mimetype="image/png")


@app.route("/corrected")
def list_corrected():
    owners = ProfessorAssignment.query.all()
    rows = []
    for c in (
        QuestionCorrection.query.filter(QuestionCorrection.evaluated.is_(True))
        .order_by(
            QuestionCorrection.exam_id, QuestionCorrection.course, QuestionCorrection.question_number, QuestionCorrection.id
        )
        .all()
    ):
        rows.append((c, assigned_professor(c, owners)))
    return render_template("corrected.html", rows=rows)


@app.route("/scans")
def scans():
    exams = {}
    for c in QuestionCorrection.query.order_by(
        QuestionCorrection.exam_id, QuestionCorrection.course, QuestionCorrection.sheet_id, QuestionCorrection.question_number
    ).all():
        exams.setdefault(c.exam_label, {}).setdefault(c.sheet_id, []).append(c)
    return render_template("scans.html", exams=exams)


if __name__ == "__main__":
    app.run(port=5004, debug=True)
