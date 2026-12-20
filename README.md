# ADINT Part 2 – checklist

Ports: user 5001 · admin 5002 · printing 5003 · correction 5004 · grades 5005 · presence 5006 · log 5007 · **proxy 8000**
(8000 and not 5000: on macOS, 5000 is used by AirPlay Receiver.)

## A/B – Proxy  (done, see `proxy/`)
- [x] Login page, credentials validated by the User service (`POST /api/login`, new)
- [x] Session cookie, logout (POST), safe `next` redirect
- [x] Role check: allow-list per role in `proxy/config.py` (`ACCESS`)
- [x] Menu per role (`MENU`), injected in every forwarded page; the service's own `<nav>` is removed
- [x] Forwarding GET/POST (forms, multipart uploads, PDF/PNG downloads) to admin, printing, correction, grades, presence
- [x] Links/forms/redirects/cookies of the services rewritten so the browser stays on the proxy
- [x] Identity sent to services as `X-User-Id`, `X-User-Role`, `X-User-Name` (URL-encoded); browser-supplied ones are dropped
- [x] Student limited to own enrollments on `/admin/students`
- [x] Log hook (`log_event`), off until `LOG_URL` is set
- [x] 15 automated tests (`proxy/test_proxy.py`)
- [ ] ~~Add menu entries when the services exist: Dashboard (AD_6), My grades (ST_2)~~

## C – Exam Presence service (port 5006)
- [ ] ~~Flask app, SQLite, table `Student_exam_attendance` (student id card number, exam id, sheet id, date/time)~~
- [ ] ~~Single page: pick exam, type student id, scan QR code, upload (JavaScript + AJAX, camera needs HTTPS or localhost)~~
- [ ] ~~REST endpoint to register attendance~~
- [ ] ~~Validations: exam exists (Admin), student exists and is enrolled (User/Admin), sheet exists and belongs to the exam (Printing), sheet not used twice, student not registered twice~~
- [ ] ~~REST endpoints for others: sheet -> student, students that attended an exam (dashboard)~~

## D – Missing functionality and validations in existing services
User service
- [ ] ~~Decide identifier type (study the theory: sequential ints are guessable)~~
Admin service
- [ ] ~~Validate student ids against the User service when enrolling; dropdowns/forms with real values~~
- [ ] ~~Filter `/students` by `X-User-Id` for students (hide the student picker)~~
- [ ] ~~REST: exams, enrolled students, counts for the dashboard~~
Printing service
- [ ] Keep XML-RPC; REST read endpoints for sheets/exam membership
- [ ] ~~Decide what to do with `student_id` / `invigilator_id` columns (presence service now owns that)~~
Correction service
- [ ] ~~Assign professors: check exam (Admin) and professor (User, role) exist~~
- [ ] ~~Upload: check number of pages, missing pages, sheets belong to the exam (Printing), repeated sheets~~
- [ ] ~~Filter assigned / corrected lists by `X-User-Id` for professors (today every professor sees everything)~~
- [ ] ~~Define what repeating "distribute to professors" / "order printing" does (update or ignore, with a clear message)~~
- [ ] Push question grades to the Grades service (REST)
- [ ] REST: PDF/page status per exam (dashboard), page image for a sheet (ST_3)
Grades service (port 5005, new)
- [ ] Table `Exams_grade` (id, exam id, sheet id, grade(s))
- [ ] REST endpoint receiving grades; exam grade = sum of the 4 questions, only when all 4 are corrected
- [ ] Student page: grades of enrolled exams (ST_2) + button to the scan and corrections (ST_3, QR blurred)

## E – Dashboard (Admin service, AD_6)
- [ ] ~~Table per exam: enrolled · attended · PDFs inserted · PDFs with missing pages · corrected exams~~

## F – Log service (port 5007)
- [ ] ~~Flask app writing a text file: client, server, endpoint, user, resource~~
- [ ] ~~`POST /api/logs` (what the proxy hook already sends)~~
- [ ] ~~Log browser->proxy, proxy HTTP access, and REST calls between services~~

## Delivery
- [ ] Revisit Part 1 simplifications and fix what is now wrong
- [ ] Zip with all services + short document (functionalities, endpoints/pages per service, SQLAlchemy classes)
- [ ] Short report on AI use
- [ ] Present progress in labs: 30 Nov–2 Dec, 7 and 9 Dec, 14 and 16 Dec
- [ ] Deadline: 20 Dec 2026, 20:00 on FENIX (the statement says Friday, but that day is a Sunday: confirm)

## Running
```
pip install -r <service>/requirements.txt      # each service
python user_service/app.py                      # 5001
python admin_service/app.py                     # 5002
python printing_service/app.py                  # 5003
python correction_service/app.py                # 5004
python proxy/app.py                             # 8000  -> http://127.0.0.1:8000
```
Superusers keep using the User service directly (http://127.0.0.1:5001).

Environment (all services):
- `HOST` (default 127.0.0.1): `HOST=0.0.0.0` to reach the proxy from a phone or to run services on other machines; then point the `*_URL` variables at them.
- `FLASK_DEBUG=1`: Werkzeug debugger and auto-reload (off by default).
- `INTERNAL_KEY`: must be the same on every service (default `dev-internal-key`, each service warns at startup).
- The phone camera in the Presence page needs HTTPS when not on localhost; the typed sheet id field and the scan-from-image option still work.
