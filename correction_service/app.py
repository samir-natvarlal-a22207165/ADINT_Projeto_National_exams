"""scan correction; ADMIN_URL defaults to http://127.0.0.1:5002."""
import io
import math
import os
import sys
from datetime import datetime

import pymupdf
import requests

from flask import Flask, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy import and_
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from grades_sync import mark_pending, send_pending
from models import MAX_GRADE_PER_QUESTION, ExamCorrectionPdf, ProfessorAssignment, QuestionCorrection, db, utc_now
from pdf_utils import QUESTIONS, InvalidPdfError, split_scan
from tracing import init_tracing, logged_request
from utils import UUIDConverter, parse_positive_int, parse_uuid

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ADMIN_URL = os.environ.get("ADMIN_URL", "http://127.0.0.1:5002").rstrip("/")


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
        response = logged_request("GET", ADMIN_URL + path, "admin")
    except requests.RequestException:
        raise ValueError("The admin service is not available")
    if response.status_code == 404:
        if path.endswith("/sheets"):
            return []
        raise ValueError("exam does not exist")
    if response.status_code == 502:
        try:
            message = response.json()["error"]
        except (ValueError, KeyError, TypeError):
            message = None
        if isinstance(message, str) and message:
            raise ValueError(message)
    if response.status_code != 200:
        raise ValueError("The admin service is not available")
    try:
        return response.json()
    except ValueError:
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
            assignment = db.session.query(ProfessorAssignment).filter(
                ProfessorAssignment.exam_id == exam_id, ProfessorAssignment.question_number == question).first()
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
    rows = db.session.query(ProfessorAssignment).order_by(
        ProfessorAssignment.exam_date, ProfessorAssignment.exam_id, ProfessorAssignment.question_number).all()
    return render_template("assignments.html", assignments=rows, questions=range(1, QUESTIONS + 1), exams=exams)


def read_upload(data, exam_id):
    """(usable sheets, warnings, problems) of an uploaded scan.

    The problems list the pages and sheets of the PDF that could not be used;
    the sheets that could are still returned.
    """
    found, problems = split_scan(data)
    if not found:
        return [], [], problems
    printed = admin_get("/api/exams/%s/sheets" % exam_id)
    try:
        if not isinstance(printed, list):
            raise ValueError
        printed = {parse_uuid(value, "sheet identifier") for value in printed}
    except ValueError:
        raise ValueError("The admin service is not available")
    warnings, sheets, seen = [], [], {}
    for position, value, pngs in found:
        try:
            sheet_id = parse_uuid(value, "sheet identifier")
        except ValueError:
            warnings.append("Sheet %d of the PDF was skipped: its QR code ('%s') is not a sheet identifier."
                            % (position, value[:40]))
            continue
        if sheet_id not in printed:
            warnings.append("Sheet %d of the PDF was skipped: it does not belong to the selected exam" % position)
            continue
        if sheet_id in seen:
            warnings.append("Sheet %d of the PDF was skipped: sheet %s already appears as sheet %d of the same PDF."
                            % (position, sheet_id, seen[sheet_id]))
        else:
            seen[sheet_id] = position
            sheets.append((sheet_id, pngs))
    return sheets, warnings, problems


def find_conflicts(sheets):
    """Sheets of an upload that were already uploaded before.

    Returns [(sheet_id, previous_pdf, graded_answers)] ordered by sheet.
    """
    sheet_ids = [sheet_id for sheet_id, _ in sheets]
    previous = {}
    for c in db.session.query(QuestionCorrection).filter(QuestionCorrection.sheet_id.in_(sheet_ids)).order_by(
        QuestionCorrection.sheet_id, QuestionCorrection.question_number
    ):
        entry = previous.setdefault(c.sheet_id, [c.pdf, 0])
        entry[1] += 1 if c.evaluated else 0
    return [(sheet_id, pdf, graded) for sheet_id, (pdf, graded) in sorted(previous.items())]


def save_sheets(pdf, sheets):
    """Create the question pages of an upload, replacing the ones of the same sheets."""
    sheet_ids = [sheet_id for sheet_id, _ in sheets]
    db.session.query(QuestionCorrection).filter(QuestionCorrection.sheet_id.in_(sheet_ids)).delete(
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
    mark_pending(sheet_ids)  # replaced sheets lose their grades
    db.session.commit()
    send_pending()


def stored_name(original):
    name = secure_filename(original or "") or "scan.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return "%s_user-%s_%s" % (utc_now().strftime("%Y%m%d-%H%M%S"), parse_uuid(request.headers.get("X-User-Id"), "uploader identifier"), name)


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
            sheets, warnings, problems = read_upload(data, exam_id)
            filename = stored_name(file.filename)
        except ValueError as e:
            flash(str(e), "error")
        else:
            for warning in warnings:
                flash(warning, "warning")
            for problem in problems:
                flash("Skipped: " + problem, "warning")
            incomplete_reason = "; ".join(problems) or None
            if not sheets:
                if incomplete_reason:
                    pdf = ExamCorrectionPdf(exam_id=exam_id, course=course, exam_date=exam_date,
                                            filename=filename, pdf_file=data, confirmed=True,
                                            complete=False, incomplete_reason=incomplete_reason)
                    db.session.add(pdf)
                    db.session.commit()
                    flash("The PDF was saved as incomplete, no sheet of it could be used.", "warning")
                    return redirect(url_for("upload_scan"))
                flash("No sheet of the PDF could be used, nothing was saved.", "error")
            else:
                pdf = ExamCorrectionPdf(
                    exam_id=exam_id, course=course, exam_date=exam_date, filename=filename, pdf_file=data,
                    complete=not incomplete_reason, incomplete_reason=incomplete_reason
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
                        "Uploaded '%s' for exam %s: %d sheet(s), %d question page(s)%s."
                        % (pdf.filename, pdf.exam_label, len(sheets), len(sheets) * QUESTIONS,
                           "; the PDF was saved as incomplete" if incomplete_reason else ""),
                        "warning" if incomplete_reason else "ok",
                    )
                    return redirect(url_for("upload_scan"))
    uploads = []
    for pdf in db.session.query(ExamCorrectionPdf).order_by(
            ExamCorrectionPdf.uploaded_at.desc(), ExamCorrectionPdf.id.desc()).all():
        pages = db.session.query(QuestionCorrection).filter(QuestionCorrection.pdf_id == pdf.id).count()
        uploads.append((pdf, pages // QUESTIONS))
    return render_template("upload.html", uploads=uploads, exams=exams)


@app.route("/uploads/<uuid:pdf_id>/confirm", methods=["GET", "POST"])
def confirm_upload(pdf_id):
    pdf = db.session.query(ExamCorrectionPdf).filter(ExamCorrectionPdf.id == pdf_id).first_or_404()
    if pdf.confirmed:
        flash("That upload was already confirmed.", "error")
        return redirect(url_for("upload_scan"))
    try:
        sheets, warnings, problems = read_upload(pdf.pdf_file, pdf.exam_id)
        if not sheets:
            raise ValueError("No sheet of the PDF could be used, nothing was saved.")
        for warning in warnings:
            flash(warning, "warning")
    except ValueError as e:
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
    pdf = db.session.query(ExamCorrectionPdf).filter(ExamCorrectionPdf.id == pdf_id).first_or_404()
    if not pdf.confirmed:
        db.session.delete(pdf)
        db.session.commit()
        flash("Upload cancelled, nothing was replaced.", "ok")
    return redirect(url_for("upload_scan"))


@app.route("/uploads/<uuid:pdf_id>/original.pdf")
def upload_original(pdf_id):
    pdf = db.session.query(ExamCorrectionPdf).filter(ExamCorrectionPdf.id == pdf_id).first_or_404()
    return send_file(io.BytesIO(pdf.pdf_file), mimetype="application/pdf", download_name=pdf.filename)


def owned_corrections():
    return db.session.query(QuestionCorrection).join(ProfessorAssignment, and_(
        ProfessorAssignment.exam_id == QuestionCorrection.exam_id,
        ProfessorAssignment.question_number == QuestionCorrection.question_number
    )).filter(ProfessorAssignment.professor_id == g.user_id,
              g.user_role == "professor").order_by(QuestionCorrection.exam_date, QuestionCorrection.exam_id,
                                                  QuestionCorrection.question_number, QuestionCorrection.id)


def owns_answer(answer):
    return g.user_role == "professor" and g.user_id is not None and db.session.query(ProfessorAssignment).filter(
        ProfessorAssignment.exam_id == answer.exam_id, ProfessorAssignment.question_number == answer.question_number,
        ProfessorAssignment.professor_id == g.user_id).first() is not None


@app.route("/corrections")
def list_assigned():
    send_pending()  # retry what failed before
    owners = db.session.query(ProfessorAssignment).filter(ProfessorAssignment.professor_id == g.user_id).all()
    rows = [(answer, assigned_professor(answer, owners)) for answer in owned_corrections().all()]
    return render_template("corrections.html", rows=rows)


@app.route("/corrections/<uuid:correction_id>", methods=["GET", "POST"])
def correct(correction_id):
    c = db.session.query(QuestionCorrection).filter(QuestionCorrection.id == correction_id).first_or_404()
    if not owns_answer(c):
        return render_template("forbidden.html"), 403
    if request.method == "POST":
        raw = (request.form.get("grade") or "").strip().replace(",", ".")
        try:
            grade = float(raw)
            if not (math.isfinite(grade) and 0 <= grade <= MAX_GRADE_PER_QUESTION):
                raise ValueError
        except ValueError:
            flash("Grade must be a number from 0 to %s." % MAX_GRADE_PER_QUESTION, "error")
        else:
            c.grade = grade
            c.evaluated = True
            mark_pending([c.sheet_id])
            db.session.commit()
            send_pending()
            flash("Grade %g saved for answer %s (question %d)." % (grade, c.id, c.question_number), "ok")
            return redirect(url_for("list_assigned"))
    owner = assigned_professor(c, db.session.query(ProfessorAssignment).all())
    return render_template("correct.html", c=c, owner=owner)


@app.route("/corrections/<uuid:correction_id>/image.png")
def correction_image(correction_id):
    c = db.session.query(QuestionCorrection).filter(QuestionCorrection.id == correction_id).first_or_404()
    if not owns_answer(c):
        return render_template("forbidden.html"), 403
    return send_file(io.BytesIO(c.page_png), mimetype="image/png")


@app.route("/corrected")
def list_corrected():
    owners = db.session.query(ProfessorAssignment).filter(ProfessorAssignment.professor_id == g.user_id).all()
    rows = [(answer, assigned_professor(answer, owners)) for answer in
            owned_corrections().filter(QuestionCorrection.evaluated.is_(True)).all()]
    return render_template("corrected.html", rows=rows)


@app.route("/api/sheets/<uuid:sheet_id>")
def sheet(sheet_id):
    """One sheet: its grades as JSON, or the scanned answers, each page with its grade, as a PDF (Accept)."""
    answers = db.session.query(QuestionCorrection).filter(QuestionCorrection.sheet_id == sheet_id).order_by(
        QuestionCorrection.question_number).all()
    if not answers:
        return jsonify(error="not found"), 404
    if request.accept_mimetypes.best_match(["application/json", "application/pdf"]) != "application/pdf":
        grades = {str(n): None for n in range(1, QUESTIONS + 1)}
        for answer in answers:
            grades[str(answer.question_number)] = answer.grade if answer.evaluated else None
        return jsonify(sheet_id=sheet_id, exam_id=answers[0].exam_id, grades=grades)
    with pymupdf.open() as document:
        for answer in answers:
            with pymupdf.open(stream=answer.page_png, filetype="png") as image:
                width, height = image[0].rect.width / 2, image[0].rect.height / 2  # pages were rendered at 2x
            page = document.new_page(width=width, height=height)
            page.insert_image(page.rect, stream=answer.page_png)
            grade = "%g / %d" % (answer.grade, MAX_GRADE_PER_QUESTION) if answer.evaluated else "not corrected"
            page.insert_text((width / 2 - 70, 75), "Question %d: %s" % (answer.question_number, grade),
                             fontsize=16, color=(0.8, 0, 0))
        data = document.tobytes()
    return send_file(io.BytesIO(data), mimetype="application/pdf", download_name="exam.pdf")


@app.route("/api/exam-stats")
def exam_stats():
    exams = {}
    pdfs_with_pages = {pdf_id for (pdf_id,) in db.session.query(QuestionCorrection.pdf_id).distinct()}
    for pdf in db.session.query(ExamCorrectionPdf).filter(ExamCorrectionPdf.confirmed.is_(True)).all():
        entry = exams.setdefault(pdf.exam_id, {"exam_id": pdf.exam_id, "pdfs_complete": 0,
                                              "pdfs_incomplete": 0, "sheets_received": 0, "sheets_corrected": 0})
        if not pdf.complete:
            entry["pdfs_incomplete"] += 1
        elif pdf.id in pdfs_with_pages:  # a complete pdf whose sheets were all replaced by later uploads does not count
            entry["pdfs_complete"] += 1
    sheets = {}
    for answer in db.session.query(QuestionCorrection).join(ExamCorrectionPdf).filter(
            ExamCorrectionPdf.confirmed.is_(True)).all():
        sheets.setdefault((answer.exam_id, answer.sheet_id), {})[answer.question_number] = answer.evaluated
    for (exam_id, sheet_id), questions in sheets.items():
        exams[exam_id]["sheets_received"] += 1
        if set(questions) == set(range(1, QUESTIONS + 1)) and all(questions.values()):
            exams[exam_id]["sheets_corrected"] += 1
    return jsonify(exams=[exams[exam_id] for exam_id in sorted(exams)])


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return error


if __name__ == "__main__":
    if app.config["INTERNAL_KEY"] == "dev-internal-key":
        print("Warning: INTERNAL_KEY is not set, using the development key dev-internal-key; "
              "set the same INTERNAL_KEY for every service.", file=sys.stderr)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=5004, debug=os.environ.get("FLASK_DEBUG") == "1")
