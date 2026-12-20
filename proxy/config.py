"""service urls, role access and menus; each url defaults to its local service port."""
import os


def _url(name, default):
    return os.environ.get(name, default).rstrip("/")


USER_URL = _url("USER_URL", "http://127.0.0.1:5001")
LOG_URL = _url("LOG_URL", "http://127.0.0.1:5007")
SERVICES = {
    "admin": _url("ADMIN_URL", "http://127.0.0.1:5002"),
    "printing": _url("PRINTING_URL", "http://127.0.0.1:5003"),
    "correction": _url("CORRECTION_URL", "http://127.0.0.1:5004"),
    "grades": _url("GRADES_URL", "http://127.0.0.1:5005"),
    "presence": _url("PRESENCE_URL", "http://127.0.0.1:5006"),
    "log": LOG_URL,
}
ROLES = ["administrator", "professor", "student", "exam invigilator"]
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}"
ANY = None
GET = ("GET",)
# the presence page, its scripts and the REST calls the page makes; /api/exam-stats and /api/students/... are for services
PRESENCE = [
    ("presence", r"/", GET),
    ("presence", r"/static/presence\.js", GET),
    ("presence", r"/static/jquery-3\.7\.1\.min\.js", GET),
    ("presence", r"/static/html5-qrcode\.min\.js", GET),
    ("presence", r"/api/exams", GET),
    ("presence", rf"/api/exams/{UUID}/attendances", ("GET", "POST")),
    ("presence", rf"/api/attendances/{UUID}", ("DELETE",)),
]
ACCESS = {
    "administrator": [
        ("admin", r"/", GET),
        ("admin", r"/exams", GET),
        ("admin", r"/exams/schedule", ANY),
        ("admin", rf"/exams/{UUID}/enroll", ANY),
        ("admin", rf"/exams/{UUID}/print", ("POST",)),
        ("admin", rf"/exams/{UUID}/students/{UUID}/unenroll", ("POST",)),
        ("admin", r"/students", GET),
        ("admin", r"/dashboard", GET),
        ("printing", r"/", GET),
        ("printing", r"/exams", GET),
        ("printing", rf"/exams/{UUID}/sheets", GET),
        ("printing", rf"/exams/{UUID}/sheets\.pdf", GET),
        ("correction", r"/", GET),
        ("correction", r"/assignments", ANY),
        ("correction", r"/static/jquery-3\.7\.1\.min\.js", GET),
        ("correction", r"/upload", ANY),
        ("correction", rf"/uploads/{UUID}/confirm", ANY),
        ("correction", rf"/uploads/{UUID}/cancel", ("POST",)),
        ("correction", rf"/uploads/{UUID}/original\.pdf", GET),
        ("log", r"/", GET),
        ("log", r"/logs", GET),
        ("log", r"/traces", GET),
    ],
    "professor": [
        ("correction", r"/", GET),
        ("correction", r"/corrections", GET),
        ("correction", rf"/corrections/{UUID}", ANY),
        ("correction", rf"/corrections/{UUID}/image\.png", GET),
        ("correction", r"/corrected", GET),
    ],
    "student": [("admin", r"/students", GET), ("grades", r"/", GET), ("grades", r"/grades", GET),
                ("grades", rf"/exams/{UUID}/scan\.pdf", GET)],
    "exam invigilator": PRESENCE,
}
# forms the proxy checks (and rebuilds) before forwarding; the functions are in app.py under the same key
VALIDATORS = [
    ("admin", rf"/exams/{UUID}/enroll", "POST", "enrollment"),
    ("correction", r"/assignments", "POST", "professor"),
]
# scan processing grows with the number of sheets, so these routes get a longer timeout (GET confirm also splits the PDF)
SLOW = [
    ("correction", r"/upload", ("POST",)),
    ("correction", rf"/uploads/{UUID}/confirm", ("GET", "POST")),
]
SLOW_TIMEOUT = 600
MENU = {
    "administrator": [
        ("Exams", "/admin/exams"),
        ("Schedule an exam", "/admin/exams/schedule"),
        ("Student enrollments", "/admin/students"),
        ("Resolution sheets", "/printing/exams"),
        ("Assign professors", "/correction/assignments"),
        ("Upload scans", "/correction/upload"),
        ("Dashboard", "/admin/dashboard"),
        ("Logs", "/log/logs"),
    ],
    "professor": [
        ("Answers to correct", "/correction/corrections"),
        ("Corrected answers", "/correction/corrected"),
    ],
    "student": [("My exams", "/admin/students"), ("My grades", "/grades/grades")],
    "exam invigilator": [("Exam presence", "/presence/")],
}
