"""Fills the running system with sample users and exams at different stages (run.sh -y calls it).

    python sample/populate.py SUPERUSER_LOGIN SUPERUSER_PASSWORD

Reads the service addresses and the internal key from the environment that run.sh exports.
Everything is done through the real pages and APIs as the real roles; the internal key is only
used to read ids and the final numbers. The scans it generates are saved in sample/scans/.
"""
import csv
import datetime
import html
import os
import random
import re
import sys
import time
from pathlib import Path

import pymupdf
import requests

HERE = Path(__file__).resolve().parent
ENV = os.environ
PROXY = "http://127.0.0.1:%s" % ENV["PROXY_PORT"]
KEY = {"X-Internal-Key": ENV["INTERNAL_KEY"]}
PASSWORD = "example-only"
ADMIN, INVIGILATORS = "ana.admin", ["carlos.invigilator", "patricia.invigilator"]
RUI, MARTA, HELENA, JORGE, SOFIA = ("%s.professor" % name for name in ("rui", "marta", "helena", "jorge", "sofia"))
SHEET_PAGES = 5  # instructions page + 4 questions

# stage of each exam: how many enrolled students attended, which sheets of the printed PDF are scanned
# (first, last + 1, (sheet, page) left out), the professor of each question and how many answers of each
# question were graded (None = all)
EXAMS = [
    {"course": "Distributed Applications", "days": 20, "enrolled": "distributed-applications", "printed": True,
     "attended": 9, "scans": [(0, 9, None)], "professors": [RUI, MARTA, HELENA, JORGE],
     "graded": [None, None, None, None]},
    {"course": "Databases", "days": 25, "enrolled": "databases", "printed": True,
     "attended": 8, "scans": [(0, 6, None), (6, 8, (7, 3))], "professors": [SOFIA, RUI, MARTA, HELENA],
     "graded": [None, None, None, 3]},
    {"course": "Computer Networks", "days": 30, "enrolled": "computer-networks", "printed": True,
     "attended": 6, "scans": [], "professors": [JORGE, JORGE, SOFIA, SOFIA], "graded": [0, 0, 0, 0]},
    {"course": "Signals and Systems", "days": 40, "enrolled": "signals-and-systems", "printed": False,
     "attended": 0, "scans": [], "professors": None, "graded": None},
    {"course": "Computer Architecture", "days": 50, "enrolled": None, "printed": False,
     "attended": 0, "scans": [], "professors": None, "graded": None},
]


class Browser(requests.Session):
    """A logged-in session on the proxy; paths starting with / are relative to it."""

    def __init__(self, base, login, password):
        super().__init__()
        self.base = base
        if self.post("/login", data={"login": login, "password": password}).status_code != 200:
            sys.exit("Could not log in as %s." % login)

    def request(self, method, url, **kwargs):
        reply = super().request(method, self.base + url if url.startswith("/") else url, timeout=600, **kwargs)
        if reply.status_code >= 400 and url != "/login":
            sys.exit("%s %s failed (%d): %s" % (method, url, reply.status_code, reply.text[:300]))
        return reply


def exams_by_course():
    exams = requests.get(ENV["ADMIN_URL"] + "/api/exams", headers=KEY).json()
    return {exam["course"]: exam["id"] for exam in exams}


def flash_message(page, pattern):
    found = re.search(pattern, page)
    return html.unescape(found.group(0)) if found else "(no answer)"


def load_users(login, password):
    print("Users (sample/users.csv)...")
    superuser = requests.Session()
    superuser.post(ENV["USER_URL"] + "/login", data={"login": login, "password": password})
    with open(HERE / "users.csv", "rb") as file:
        page = superuser.post(ENV["USER_URL"] + "/users/bulk", files={"file": ("users.csv", file, "text/csv")}).text
    found = re.findall(r"\d+ user\(s\) added|\d+ row\(s\) skipped", page)
    print("  " + (", ".join(found) or "no answer from the user service (wrong superuser password?)"))


def student_numbers(name):
    with open(HERE / "enrollments" / (name + ".csv"), newline="") as file:
        return [int(row["student_number"]) for row in csv.DictReader(file)]


def write_answer(page, rng):
    """Some blue 'handwriting' on a question page, below the title and between the QR codes."""
    lines = ["Answer: see the diagram and the notes below.", "First we define the problem and the inputs,",
             "then we apply the method from the lectures", "and check the result with a small example.",
             "Therefore the solution is correct."]
    y = 190
    for line in lines[:rng.randint(3, 5)]:
        page.insert_text((70 + rng.randint(0, 12), y), line, fontname="heit", fontsize=14, color=(0.1, 0.1, 0.6))
        y += 30 + rng.randint(0, 6)
    page.draw_line((70, y), (70 + rng.randint(150, 300), y + rng.randint(-6, 6)), color=(0.1, 0.1, 0.6), width=1.5)


def scan(printed, first, last, skip, seed):
    """A 'scanned' copy (every page is an image) of the sheets first..last-1 of the printed PDF."""
    rng = random.Random(seed)
    result = pymupdf.open()
    with pymupdf.open(stream=printed, filetype="pdf") as source:
        for sheet in range(first, last):
            for number in range(1, SHEET_PAGES + 1):
                if skip == (sheet, number):
                    continue
                page = source[sheet * SHEET_PAGES + number - 1]
                if number > 1:
                    write_answer(page, rng)
                image = page.get_pixmap(dpi=150, alpha=False).tobytes("jpg", jpg_quality=70)
                scanned = result.new_page(width=page.rect.width, height=page.rect.height)
                scanned.insert_image(scanned.rect, stream=image)
    data = result.tobytes(garbage=3, deflate=True)
    result.close()
    return data


def grade_answers(professor, course, question, count, rng):
    """Grade the first `count` pending answers of a question (None = all) in the professor's list."""
    page = professor.get("/correction/corrections").text
    rows = re.findall(r"<td>(%s)</td>\s*<td>%s \([\d-]+\)</td>\s*<td>%d</td>\s*<td>[^<]*</td>\s*<td>pending</td>" % (
        r"[0-9a-f-]{36}", re.escape(course), question), page)
    for answer_id in rows[:count]:
        grade = round(rng.triangular(0, 5, 3.5) * 2) / 2  # 0 to 5, with halves
        professor.post("/correction/corrections/" + answer_id, data={"grade": "%g" % grade})
    return len(rows[:count])


def populate_exam(spec, browsers, rng, totals):
    course = spec["course"]
    admin = browsers[ADMIN]
    date = (datetime.date.today() + datetime.timedelta(days=spec["days"])).isoformat()
    admin.post("/admin/exams/schedule", data={"course": course, "date": date})
    exam_id = exams_by_course()[course]
    print("%s (%s), exam %s" % (course, date, exam_id))
    if not spec["enrolled"]:
        return
    numbers = student_numbers(spec["enrolled"])
    with open(HERE / "enrollments" / (spec["enrolled"] + ".csv"), "rb") as file:
        page = admin.post("/admin/exams/%s/enroll" % exam_id, files={"file": ("students.csv", file, "text/csv")}).text
    print("  " + flash_message(page, r"\d+ student\(s\) enrolled, \d+ already enrolled"))
    if not spec["printed"]:
        return
    admin.post("/admin/exams/%s/print" % exam_id)
    sheets = requests.get(ENV["ADMIN_URL"] + "/api/exams/%s/sheets" % exam_id, headers=KEY).json()
    printed = admin.get("/printing/exams/%s/sheets.pdf" % exam_id).content
    print("  printing ordered: %d sheets" % len(sheets))

    # the invigilators register the students that came, each with a different sheet
    for number, sheet_id in list(zip(numbers, sheets))[:spec["attended"]]:
        invigilator = browsers[INVIGILATORS[number % len(INVIGILATORS)]]
        invigilator.post("/presence/api/exams/%s/attendances" % exam_id, json={"student_number": number, "sheet_id": sheet_id})
        totals["attendances"] += 1
    print("  %d students attended" % spec["attended"])

    # the administrator uploads the scans
    for position, (first, last, skip) in enumerate(spec["scans"], 1):
        data = scan(printed, first, last, skip, seed=position)
        name = "%s-%d.pdf" % (spec["enrolled"], position)
        (HERE / "scans").mkdir(exist_ok=True)
        (HERE / "scans" / name).write_bytes(data)
        page = admin.post("/correction/upload", data={"exam_id": exam_id}, files={"file": (name, data, "application/pdf")}).text
        totals["uploads"] += 1
        print("  uploaded %s: %s" % (name, flash_message(page, r"\d+ sheet\(s\), \d+ question page\(s\)[^<]*")))

    # the professors correct their questions
    if spec["professors"] is None:
        return
    for question, (login, count) in enumerate(zip(spec["professors"], spec["graded"]), 1):
        admin.post("/correction/assignments", data={"exam_id": exam_id, "question_number": question, "professor_login": login})
        if count != 0 and spec["scans"]:
            totals["graded"] += grade_answers(browsers[login], course, question, count, rng)
    print("  questions assigned to %s" % ", ".join(sorted(set(spec["professors"]))))


def main():
    login, password = sys.argv[1:3]
    start = time.time()
    load_users(login, password)
    if exams_by_course():
        print("Exams already exist, nothing scheduled.")
        return
    logins = [ADMIN, RUI, MARTA, HELENA, JORGE, SOFIA] + INVIGILATORS
    browsers = {name: Browser(PROXY, name, PASSWORD) for name in logins}
    totals = {"attendances": 0, "uploads": 0, "graded": 0}
    rng = random.Random(2026)
    for spec in EXAMS:
        populate_exam(spec, browsers, rng, totals)
    print("Done in %d s: %d attendances, %d uploads, %d graded answers." % (
        time.time() - start, totals["attendances"], totals["uploads"], totals["graded"]))
    print("Sample logins (password %s): %s, students 10001 to 10030" % (PASSWORD, ", ".join(logins)))
    print("The generated scans are in sample/scans/ if you want to upload them by hand.")


if __name__ == "__main__":
    main()
