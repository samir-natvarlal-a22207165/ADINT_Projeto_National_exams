from flask_sqlalchemy import SQLAlchemy

from utils import new_id

db = SQLAlchemy()


class Exam(db.Model):
    __tablename__ = "exams"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    date = db.Column(db.Date, nullable=False)
    course = db.Column(db.String(120), nullable=False)
    printing_ordered = db.Column(db.Boolean, nullable=False, default=False)

    enrollments = db.relationship(
        "Enrollment", back_populates="exam", cascade="all, delete-orphan", lazy=True
    )

    def __init__(self, **kwargs):
        kwargs.setdefault("id", new_id())
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id,
            "date": self.date.isoformat(),
            "course": self.course,
            "printing_ordered": self.printing_ordered,
            "enrolled": len(self.enrollments),
        }


class Enrollment(db.Model):
    __tablename__ = "enrolled_students"

    exam_id = db.Column(db.String(36), db.ForeignKey("exams.id"), primary_key=True)
    student_id = db.Column(db.String(36), primary_key=True)
    student_number = db.Column(db.Integer, nullable=False)

    exam = db.relationship("Exam", back_populates="enrollments")
