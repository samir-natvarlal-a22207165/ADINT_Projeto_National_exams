from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

from utils import new_id

db = SQLAlchemy()
ROLES = ["administrator", "professor", "student", "exam invigilator"]


class User(db.Model):
    __tablename__ = "users"

    # only Student overrides this: only a student may have a student number
    has_student_number = False

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    login = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(32), nullable=False)
    is_superuser = db.Column(db.Boolean, nullable=False, default=False)
    student_number = db.Column(db.Integer, unique=True, nullable=True)
    __mapper_args__ = {"polymorphic_on": role}

    def __init__(self, **kwargs):
        kwargs.setdefault("id", new_id())
        super().__init__(**kwargs)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    @classmethod
    def default_login(cls, student_number):
        """Login used when none is given."""
        return ""

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def to_dict(self):
        return {key: getattr(self, key) for key in (
            "id", "login", "name", "role", "is_superuser", "student_number"
        )}


class Student(User):
    __mapper_args__ = {"polymorphic_identity": ROLES[2]}
    has_student_number = True

    @classmethod
    def default_login(cls, student_number):
        return str(student_number) if student_number else ""


class Professor(User):
    __mapper_args__ = {"polymorphic_identity": ROLES[1]}


class Administrator(User):
    __mapper_args__ = {"polymorphic_identity": ROLES[0]}


class Invigilator(User):
    __mapper_args__ = {"polymorphic_identity": ROLES[3]}
