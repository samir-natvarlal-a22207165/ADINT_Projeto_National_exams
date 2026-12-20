from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

from utils import new_id

db = SQLAlchemy()


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)
MAX_GRADE_PER_QUESTION = 5


class ExamMixin:
    exam_id = db.Column(db.String(36), nullable=False)
    course = db.Column(db.String(120), nullable=False)
    exam_date = db.Column(db.Date, nullable=False)

    def __init__(self, **kwargs):
        kwargs.setdefault("id", new_id())
        super().__init__(**kwargs)

    @property
    def exam_label(self):
        return "%s (%s)" % (self.course, self.exam_date)


class ProfessorAssignment(ExamMixin, db.Model):
    __tablename__ = "professor_assignment"
    __table_args__ = (db.UniqueConstraint("exam_id", "question_number", name="uq_exam_question"),)

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    professor_id = db.Column(db.String(36), nullable=False)
    professor_name = db.Column(db.String(120), nullable=False)
    question_number = db.Column(db.Integer, nullable=False)

    @property
    def professor_label(self):
        return "%s (%s)" % (self.professor_name, self.professor_id)


class ExamCorrectionPdf(ExamMixin, db.Model):
    __tablename__ = "exam_correction_pdfs"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    filename = db.Column(db.String(255), nullable=False)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    confirmed = db.Column(db.Boolean, nullable=False, default=False)
    complete = db.Column(db.Boolean, nullable=False, default=True)
    incomplete_reason = db.Column(db.Text, nullable=True)
    pdf_file = db.deferred(db.Column(db.LargeBinary, nullable=False))
    corrections = db.relationship("QuestionCorrection", back_populates="pdf", cascade="all, delete-orphan", lazy=True)


class QuestionCorrection(ExamMixin, db.Model):
    __tablename__ = "question_corrections"
    __table_args__ = (db.UniqueConstraint("sheet_id", "question_number", name="uq_sheet_question"),)

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    pdf_id = db.Column(db.String(36), db.ForeignKey("exam_correction_pdfs.id"), nullable=False)
    sheet_id = db.Column(db.String(36), nullable=False)
    question_number = db.Column(db.Integer, nullable=False)
    page_png = db.deferred(db.Column(db.LargeBinary, nullable=False))
    evaluated = db.Column(db.Boolean, nullable=False, default=False)
    grade = db.Column(db.Float, nullable=True)
    pdf = db.relationship("ExamCorrectionPdf", back_populates="corrections")


class PendingGrade(db.Model):
    """Sheets whose grades still have to reach the Grades service."""
    __tablename__ = "pending_grades"

    sheet_id = db.Column(db.String(36), primary_key=True)
