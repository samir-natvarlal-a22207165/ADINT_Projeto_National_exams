from flask_sqlalchemy import SQLAlchemy

from utils import new_id

db = SQLAlchemy()
QUESTIONS = 4
MAX_GRADE_PER_QUESTION = 5


class ExamGrade(db.Model):
    """Grades of one resolution sheet. No student identity is stored here."""
    __tablename__ = "exams_grade"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    exam_id = db.Column(db.String(36), nullable=False, index=True)
    sheet_id = db.Column(db.String(36), nullable=False, unique=True)
    q1 = db.Column(db.Float, nullable=True)
    q2 = db.Column(db.Float, nullable=True)
    q3 = db.Column(db.Float, nullable=True)
    q4 = db.Column(db.Float, nullable=True)

    @property
    def grades(self):
        return [self.q1, self.q2, self.q3, self.q4]

    @property
    def total(self):
        """Exam grade, only once the 4 questions are corrected."""
        return None if None in self.grades else sum(self.grades)

    def to_dict(self):
        return {"id": self.id, "exam_id": self.exam_id, "sheet_id": self.sheet_id,
                "grades": {str(n): grade for n, grade in enumerate(self.grades, 1)}, "total": self.total}
