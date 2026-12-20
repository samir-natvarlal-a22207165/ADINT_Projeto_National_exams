from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

from utils import new_id

db = SQLAlchemy()


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PrintJob(db.Model):
    __tablename__ = "print_jobs"

    exam_id = db.Column(db.String(36), primary_key=True)
    course = db.Column(db.String(120), nullable=False)
    date = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    filename = db.Column(db.String(255), nullable=False)
    pdf_file = db.deferred(db.Column(db.LargeBinary, nullable=False))
    sheets = db.relationship("ResolutionSheet", back_populates="job", cascade="all, delete-orphan",
                             lazy=True, order_by="ResolutionSheet.sheet_number")


class ResolutionSheet(db.Model):
    __tablename__ = "resolution_sheets"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    exam_id = db.Column(db.String(36), db.ForeignKey("print_jobs.exam_id"), nullable=False)
    sheet_number = db.Column(db.Integer, nullable=False)

    job = db.relationship("PrintJob", back_populates="sheets")

    def __init__(self, **kwargs):
        kwargs.setdefault("id", new_id())
        super().__init__(**kwargs)
