#!/usr/bin/env bash
# Installs the requirements of the eight services, starts them on free ports
# (all on 127.0.0.1, with one shared internal key), creates the superuser and
# optionally fills the databases from the sample CSV files.
#
#   ./run.sh        ask before filling the databases
#   ./run.sh -y     fill them without asking
#   ./run.sh -n     do not fill them
#
# Optional environment: SUPERUSER_LOGIN / SUPERUSER_PASSWORD (default root / root),
# INTERNAL_KEY (default: a random key for this run), FLASK_DEBUG=1 (debugger and reload).
# Ctrl+C stops all the services.
set -u -o pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

VENV="$ROOT/.venv"
LOGS="$ROOT/logs"
POPULATE=ask
case "${1:-}" in
    -y|--yes) POPULATE=yes ;;
    -n|--no) POPULATE=no ;;
    "") ;;
    *) echo "usage: $0 [-y|-n]"; exit 1 ;;
esac

# --- requirements --------------------------------------------------------
python_in_venv() { # Linux/macOS use bin/, Windows (Git Bash) uses Scripts/
    for p in "$VENV/bin/python" "$VENV/Scripts/python.exe" "$VENV/Scripts/python"; do
        [ -x "$p" ] && { echo "$p"; return 0; }
    done
    return 1
}
PY=$(python_in_venv) || {
    echo "Creating the virtual environment (.venv)..."
    BASE_PY=$(command -v python3 || command -v python) || { echo "python3 is not installed"; exit 1; }
    "$BASE_PY" -m venv "$VENV" || { echo "Could not create the virtual environment"; exit 1; }
    PY=$(python_in_venv) || { echo "The virtual environment has no python"; exit 1; }
}
SERVICES="user_service admin_service printing_service correction_service grades_service presence_service log_service proxy"
for service in $SERVICES; do
    echo "Installing the requirements of $service..."
    "$PY" -m pip install -q --disable-pip-version-check -r "$service/requirements.txt" || { echo "pip failed for $service"; exit 1; }
done

# --- free ports ----------------------------------------------------------
# first free port >= $1
free_port() {
    "$PY" - "$1" <<'EOF'
import socket, sys
port = int(sys.argv[1])
while True:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            print(port)
            break
        except OSError:
            port += 1
EOF
}
next_port() { # first free port >= max($1, previous port + 1)
    local wanted=$1 previous=$2
    free_port $((previous + 1 > wanted ? previous + 1 : wanted))
}

PROXY_PORT=$(free_port 8000)
USER_PORT=$(next_port 5001 0)
ADMIN_PORT=$(next_port 5002 "$USER_PORT")
PRINTING_PORT=$(next_port 5003 "$ADMIN_PORT")
CORRECTION_PORT=$(next_port 5004 "$PRINTING_PORT")
GRADES_PORT=$(next_port 5005 "$CORRECTION_PORT")
PRESENCE_PORT=$(next_port 5006 "$GRADES_PORT")
LOG_PORT=$(next_port 5007 "$PRESENCE_PORT")

random_key() { "$PY" -c 'import secrets; print(secrets.token_hex(24))'; }
export INTERNAL_KEY="${INTERNAL_KEY:-$(random_key)}"
export PROXY_SECRET_KEY="${PROXY_SECRET_KEY:-$(random_key)}"
export USER_SECRET_KEY="${USER_SECRET_KEY:-$(random_key)}"
export USER_URL="http://127.0.0.1:$USER_PORT"
export ADMIN_URL="http://127.0.0.1:$ADMIN_PORT"
export PRINTING_URL="http://127.0.0.1:$PRINTING_PORT"
export CORRECTION_URL="http://127.0.0.1:$CORRECTION_PORT"
export GRADES_URL="http://127.0.0.1:$GRADES_PORT"
export PRESENCE_URL="http://127.0.0.1:$PRESENCE_PORT"
export LOG_URL="http://127.0.0.1:$LOG_PORT"
SUPERUSER_LOGIN="${SUPERUSER_LOGIN:-root}"
SUPERUSER_PASSWORD="${SUPERUSER_PASSWORD:-root}"
DEBUG_FLAG=""
[ "${FLASK_DEBUG:-}" = 1 ] && DEBUG_FLAG="--debug"

# --- superuser (only created if the login is free) -----------------------
(cd "$ROOT/user_service" && "$PY" seed_superuser.py --login "$SUPERUSER_LOGIN" --name Superuser \
    --password "$SUPERUSER_PASSWORD" >/dev/null 2>&1) \
    && echo "Superuser '$SUPERUSER_LOGIN' created." \
    || echo "Superuser '$SUPERUSER_LOGIN' already exists (or could not be created)."

# --- start the services --------------------------------------------------
mkdir -p "$LOGS"
PIDS=()

start() { # directory port
    local name=$1 port=$2
    (cd "$ROOT/$name" && exec "$PY" -m flask --app app run --host 127.0.0.1 --port "$port" $DEBUG_FLAG) >"$LOGS/$name.log" 2>&1 &
    PIDS+=($!)
}

stop_all() {
    trap - INT TERM EXIT
    echo
    echo "Stopping the services..."
    for pid in "${PIDS[@]}"; do
        pkill -P "$pid" 2>/dev/null   # the reloader's child (FLASK_DEBUG=1)
        kill "$pid" 2>/dev/null
    done
    exit 0
}
trap stop_all INT TERM EXIT

start log_service "$LOG_PORT"
start user_service "$USER_PORT"
start admin_service "$ADMIN_PORT"
start printing_service "$PRINTING_PORT"
start correction_service "$CORRECTION_PORT"
start grades_service "$GRADES_PORT"
start presence_service "$PRESENCE_PORT"
start proxy "$PROXY_PORT"

wait_for() { # name port: any HTTP answer means the service is up
    "$PY" - "$1" "$2" <<'EOF' || { echo "$1 did not start, see logs/$1.log"; return 1; }
import sys, time, urllib.request, urllib.error
for _ in range(60):
    try:
        urllib.request.urlopen("http://127.0.0.1:%s/" % sys.argv[2], timeout=1)
        sys.exit(0)
    except urllib.error.HTTPError:
        sys.exit(0)
    except OSError:
        time.sleep(0.5)
sys.exit(1)
EOF
}
for pair in "log_service $LOG_PORT" "user_service $USER_PORT" "admin_service $ADMIN_PORT" \
            "printing_service $PRINTING_PORT" "correction_service $CORRECTION_PORT" \
            "grades_service $GRADES_PORT" "presence_service $PRESENCE_PORT" "proxy $PROXY_PORT"; do
    wait_for $pair || exit 1
done

# --- fill the databases from the CSV files -------------------------------
populate() {
    "$PY" - "$SUPERUSER_LOGIN" "$SUPERUSER_PASSWORD" <<'EOF'
import csv, datetime, io, os, re, sys
import requests

login, password = sys.argv[1:3]
user, proxy, admin = os.environ["USER_URL"], "http://127.0.0.1:%s" % os.environ["PROXY_PORT"], os.environ["ADMIN_URL"]
key = {"X-Internal-Key": os.environ["INTERNAL_KEY"]}

print("Users (user_service/sample_users.csv)...")
su = requests.Session()
su.post(user + "/login", data={"login": login, "password": password})
with open("user_service/sample_users.csv", "rb") as f:
    page = su.post(user + "/users/bulk", files={"file": ("sample_users.csv", f, "text/csv")}).text
found = re.findall(r"\d+ user\(s\) added|\d+ row\(s\) skipped", page)
print("  " + (", ".join(found) or "no answer from the user service (wrong superuser password?)"))

exams = requests.get(admin + "/api/exams", headers=key).json()
if exams:
    print("Exams already exist, nothing scheduled.")
    sys.exit(0)
admin_user = next((u for u in requests.get(user + "/api/users", params={"role": "administrator"}, headers=key).json()
                   if u["login"] == "ana.admin"), None)
if admin_user is None:
    print("The sample administrator ana.admin does not exist, nothing scheduled.")
    sys.exit(0)
browser = requests.Session()
browser.post(proxy + "/login", data={"login": "ana.admin", "password": "example-only"})
exam_date = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
browser.post(proxy + "/admin/exams/schedule", data={"course": "Sample course", "date": exam_date})
exam_id = requests.get(admin + "/api/exams", headers=key).json()[0]["id"]
print("Exam %s ('Sample course', %s) scheduled to enroll the students in." % (exam_id, exam_date))

# the proxy refuses the whole file if one number is unknown, so only existing students are sent
known = {u["student_number"] for u in requests.get(user + "/api/users", params={"role": "student"}, headers=key).json()}
with open("admin_service/sample_students.csv", newline="", encoding="utf-8-sig") as f:
    numbers = [row["student_number"].strip() for row in csv.DictReader(f)]
numbers = [n for n in numbers if n.isdecimal() and int(n) in known]
out = io.StringIO()
out.write("student_number\n" + "".join(n + "\n" for n in numbers))
print("Students (admin_service/sample_students.csv, %d known) in exam %s..." % (len(numbers), exam_id))
page = browser.post(proxy + "/admin/exams/%s/enroll" % exam_id,
                    files={"file": ("students.csv", out.getvalue().encode(), "text/csv")}).text
found = re.findall(r"\d+ student\(s\) enrolled, \d+ already enrolled", page)
print("  " + (", ".join(found) or "no answer from the admin service"))
EOF
}

if [ "$POPULATE" = ask ]; then
    if [ -t 0 ]; then
        read -r -p "Fill the databases from the sample CSV files? [y/N] " answer
        case "$answer" in [yY]*) POPULATE=yes ;; *) POPULATE=no ;; esac
    else
        POPULATE=no
    fi
fi
[ "$POPULATE" = yes ] && PROXY_PORT="$PROXY_PORT" populate

cat <<EOF

Services running (logs in logs/):
  Proxy               http://127.0.0.1:$PROXY_PORT   <- open this one
  User service        http://127.0.0.1:$USER_PORT   (superusers: $SUPERUSER_LOGIN)
  Admin service       http://127.0.0.1:$ADMIN_PORT
  Printing service    http://127.0.0.1:$PRINTING_PORT
  Correction service  http://127.0.0.1:$CORRECTION_PORT
  Grades service      http://127.0.0.1:$GRADES_PORT
  Presence service    http://127.0.0.1:$PRESENCE_PORT
  Log service         http://127.0.0.1:$LOG_PORT
Sample users (-y): ana.admin, rui.professor, marta.professor, 10001, 10002, carlos.invigilator
                   (password: example-only)

Press Ctrl+C to stop them.
EOF
wait
