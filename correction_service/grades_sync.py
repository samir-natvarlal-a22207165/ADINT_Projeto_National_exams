"""Send the grades of resolution sheets to the Grades service.

A sheet stays in pending_grades until the Grades service accepts or rejects it, so
nothing is lost when that service is down or failing. GRADES_URL defaults to http://127.0.0.1:5005.
"""
import os

import requests

from models import PendingGrade, QuestionCorrection, db
from pdf_utils import QUESTIONS
from tracing import logged_request

GRADES_URL = os.environ.get("GRADES_URL", "http://127.0.0.1:5005").rstrip("/")


def mark_pending(sheet_ids):
    """Call before the commit that changes the grades, so both are saved together."""
    for sheet_id in set(sheet_ids):
        db.session.merge(PendingGrade(sheet_id=sheet_id))


def send_pending():
    """Try to send every pending sheet. Returns how many are still pending."""
    pending = db.session.query(PendingGrade).all()
    for position, item in enumerate(pending):
        answers = db.session.query(QuestionCorrection).filter(QuestionCorrection.sheet_id == item.sheet_id).all()
        if not answers:
            db.session.delete(item)
            continue
        grades = {str(n): None for n in range(1, QUESTIONS + 1)}
        for answer in answers:
            grades[str(answer.question_number)] = answer.grade if answer.evaluated else None
        url = "%s/api/exams/%s/sheets/%s/grades" % (GRADES_URL, answers[0].exam_id, item.sheet_id)
        try:
            response = logged_request("PUT", url, "grades", json={"grades": grades}, timeout=3)
        except requests.RequestException:
            db.session.commit()
            return len(pending) - position  # service down: do not wait for every sheet
        # 200: accepted. 4xx: rejected for good (e.g. the sheet belongs to another exam), so retrying would
        # never help; the Log service already has the failed call. 5xx: try again on the next visit.
        if response.status_code == 200 or 400 <= response.status_code < 500:
            db.session.delete(item)
    db.session.commit()
    return db.session.query(PendingGrade).count()
