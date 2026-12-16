"""Send the grades of every sheet already in the database to the Grades service."""
from flask import g

from app import app
from grades_sync import mark_pending, send_pending
from models import QuestionCorrection, db

with app.test_request_context():
    g.component = "correction"
    mark_pending(row.sheet_id for row in db.session.query(QuestionCorrection.sheet_id).distinct())
    db.session.commit()
    print("%d sheet(s) still pending" % send_pending())
