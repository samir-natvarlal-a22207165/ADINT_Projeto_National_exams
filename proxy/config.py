"""Proxy configuration: where the services are, who may use what, and the menus.

Browsers only talk to the Proxy. A service "admin" is reached at /admin/<path>,
which the Proxy forwards to <ADMIN_URL>/<path>.
"""
import os


def _url(name, default):
    return os.environ.get(name, default).rstrip("/")


USER_URL = _url("USER_URL", "http://127.0.0.1:5001")

# services reachable by the browsers through the proxy (prefix -> base URL)
SERVICES = {
    "admin": _url("ADMIN_URL", "http://127.0.0.1:5002"),
    "printing": _url("PRINTING_URL", "http://127.0.0.1:5003"),
    "correction": _url("CORRECTION_URL", "http://127.0.0.1:5004"),
    "grades": _url("GRADES_URL", "http://127.0.0.1:5005"),
    "presence": _url("PRESENCE_URL", "http://127.0.0.1:5006"),
}

# Log service (part 2, step F). Empty = logging disabled.
LOG_URL = _url("LOG_URL", "")

# ---------------------------------------------------------------------------
# Access control. For each role: (service, path regex, methods).
# The regex must match the whole path as the service sees it. methods None = any.
# Anything not listed is denied, including every /api/... path of a service.
# ---------------------------------------------------------------------------
ANY = None
GET = ("GET",)

ACCESS = {
    "administrator": [
        # AD_1, AD_2, AD_3 and the enrollment list
        ("admin", r"/", GET),
        ("admin", r"/exams", GET),
        ("admin", r"/exams/schedule", ANY),
        ("admin", r"/exams/\d+/enroll", ANY),
        ("admin", r"/exams/\d+/print", ("POST",)),
        ("admin", r"/exams/\d+/students/\d+/unenroll", ("POST",)),
        ("admin", r"/students", GET),
        ("admin", r"/dashboard", GET),  # AD_6 (not implemented yet)
        # printing service pages
        ("printing", r"/", GET),
        ("printing", r"/exams", GET),
        ("printing", r"/exams/\d+/sheets", GET),
        ("printing", r"/exams/\d+/sheets\.pdf", GET),
        # AD_4, AD_5
        ("correction", r"/", GET),
        ("correction", r"/assignments", ANY),
        ("correction", r"/upload", ANY),
        ("correction", r"/uploads/\d+/confirm", ANY),
        ("correction", r"/uploads/\d+/cancel", ("POST",)),
        ("correction", r"/uploads/\d+/original\.pdf", GET),
    ],
    "professor": [
        # PR_1, PR_2, PR_3
        ("correction", r"/", GET),
        ("correction", r"/corrections", GET),
        ("correction", r"/corrections/\d+", ANY),
        ("correction", r"/corrections/\d+/image\.png", GET),
        ("correction", r"/corrected", GET),
    ],
    "student": [
        # ST_1 (the proxy forces the student's own id, see app.py)
        ("admin", r"/students", GET),
        # ST_2, ST_3 (grades service, part 2)
        ("grades", r"/.*", ANY),
    ],
    "exam invigilator": [
        # EI_1 (single page plus its AJAX calls to the REST endpoints)
        ("presence", r"/.*", ANY),
    ],
}

# Menu of each role: (label, proxy path)
MENU = {
    "administrator": [
        ("Exams", "/admin/exams"),
        ("Schedule an exam", "/admin/exams/schedule"),
        ("Student enrollments", "/admin/students"),
        ("Resolution sheets", "/printing/exams"),
        ("Assign professors", "/correction/assignments"),
        ("Upload scans", "/correction/upload"),
    ],
    "professor": [
        ("Answers to correct", "/correction/corrections"),
        ("Corrected answers", "/correction/corrected"),
    ],
    "student": [
        ("My exams", "/admin/students"),
    ],
    "exam invigilator": [
        ("Exam presence", "/presence/"),
    ],
}
