from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

from utils import new_id

db = SQLAlchemy()


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Attendance(db.Model):
    """A student registered in an exam with the resolution sheet that was handed to them."""
    __tablename__ = "student_exam_attendance"
    __table_args__ = (db.UniqueConstraint("exam_id", "student_number", name="uq_exam_student"),)

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    exam_id = db.Column(db.String(36), nullable=False, index=True)
    # the number typed by the invigilator (the "student identity card number")
    student_number = db.Column(db.Integer, nullable=False)
    # read from the QR code; a sheet can be used once
    sheet_id = db.Column(db.String(36), nullable=False, unique=True)
    registered_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    registered_by = db.Column(db.String(36), nullable=True)

    def to_dict(self):
        return {"id": self.id, "exam_id": self.exam_id, "student_number": self.student_number,
                "sheet_id": self.sheet_id, "registered_at": self.registered_at.replace(tzinfo=timezone.utc).isoformat(),
                "registered_by": self.registered_by}
