"""NotesApp - a small grades application.

Deliberately insecure teaching app for the EPITA Computer Security course.
Do not deploy this anywhere real.
"""
import os
import csv
import io
import json
import hmac
import time
import secrets
import base64
import hashlib
import subprocess

from csv_integrity import CsvIntegrity, CsvIntegrityError
from login_limiter import LoginLimiter

from comment_crypto import CommentCipher, CommentIntegrityError

import psycopg2
import psycopg2.extras
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from flask import (
    Flask, request, session, redirect, url_for,
    render_template, Response, jsonify, abort, make_response,
)

# --- Configuration ------------------------------------------------------------
# All configuration comes from the environment (docker-compose.yml; secret values from .env).
DB_HOST = os.environ.get("DB_HOST", "db")
DB_NAME = os.environ.get("DB_NAME", "notesapp")
DB_USER = os.environ.get("DB_USER", "notesapp")
DB_PASSWORD = os.environ["POSTGRES_PASSWORD"]
JWT_SECRET = os.environ["JWT_SECRET"]
SECRET_KEY = os.environ["SECRET_KEY"]

app = Flask(__name__)
ph = PasswordHasher()
app.secret_key = SECRET_KEY
# Defence in depth: the browser keeps the session cookie off most cross-site POSTs.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


# --- CSRF protection (flaw #11) ---------------------------------------------
def csrf_token():
    """One random secret per session. Our own forms print it; other sites cannot read it."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    """Every state-changing POST must carry the session's token."""
    if request.method == "POST" and request.endpoint != "login":
        # Reading the form parses the body, so keep the upload bound that /verify-export
        # used to apply before parsing (see verify_export()).
        if request.content_length is not None and request.content_length > MAX_EXPORT_UPLOAD + 64 * 1024:
            abort(413)
        expected = session.get("csrf")
        sent = request.form.get("csrf_token", "")
        if not expected or not hmac.compare_digest(sent, expected):
            abort(400, "CSRF token missing or wrong")

# Session 03: fail at startup if the homework key is absent or invalid.
COMMENT_CIPHER = CommentCipher.from_environment()


@app.errorhandler(CommentIntegrityError)
def invalid_comment(_error):
    return jsonify({"error": "Comment verification failed."}), 500


# Class 13: limits on wrong passwords, per account and per address (flaw #9).
LIMITER = LoginLimiter()


def client_address():
    """The caller's address. Behind nginx (X-Real-IP) only if the operator says the proxy is trusted."""
    if os.environ.get("NOTESAPP_TRUST_X_REAL_IP") == "1":
        forwarded = request.headers.get("X-Real-IP", "").strip()
        if forwarded:
            return forwarded
    return request.remote_addr or "unknown"


CSV_INTEGRITY = CsvIntegrity.from_environment()
MAX_EXPORT_UPLOAD = 10 * 1024 * 1024

LOG_FILE = os.environ.get("NOTESAPP_LOG", "/var/log/notesapp/app.log")


def log(msg):
    """Very small access log. No rotation, no policy (see flaw #14)."""
    try:
        with open(LOG_FILE, "a") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


# --- Database -----------------------------------------------------------------
def get_db():
    conn = psycopg2.connect(
        host=DB_HOST, dbname=DB_NAME, user=DB_USER, password=DB_PASSWORD,
        cursor_factory=psycopg2.extras.RealDictCursor,
    )
    conn.autocommit = True
    return conn


# --- Minimal JWT (deliberately weak) ------------------------------------------
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    s += "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s)


def make_jwt(payload: dict) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    h = _b64url(json.dumps(header).encode())
    p = _b64url(json.dumps(payload).encode())
    signing_input = f"{h}.{p}".encode()
    sig = hmac.new(JWT_SECRET.encode(), signing_input, hashlib.sha256).digest()
    return f"{h}.{p}.{_b64url(sig)}"


def verify_jwt(token: str):
    """Decode a JWT and return its payload only if the HS256 signature is valid.

    Class 7 fix for flaw #4: the server pins the algorithm, so "alg":"none" and
    every other header value are rejected, and the key is a long random secret.
    """
    try:
        h_b64, p_b64, sig_b64 = token.split(".")
    except ValueError:
        return None
    try:
        header = json.loads(_b64url_decode(h_b64))
        payload = json.loads(_b64url_decode(p_b64))
    except Exception:
        return None

    # The SERVER decides the algorithm. The token's header does not get to choose.
    # Anything that is not exactly HS256 (including "none") is rejected.
    if header.get("alg") != "HS256":
        return None
    signing_input = f"{h_b64}.{p_b64}".encode()
    expected = _b64url(hmac.new(JWT_SECRET.encode(), signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig_b64):
        return None
    return payload


def current_identity():
    """Return the acting identity from a Bearer JWT if present, else the session."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        payload = verify_jwt(auth[7:].strip())
        if payload:
            return payload
    if "user_id" in session:
        return {"user_id": session["user_id"], "username": session.get("username"),
                "role": session.get("role")}
    return None


# --- Auth helpers -------------------------------------------------------------
def is_argon2_hash(value: str) -> bool:
    return value.startswith("$argon2")


def login_required(role=None):
    if "user_id" not in session:
        return False
    if role and session.get("role") != role:
        return False
    return True


# --- Routes -------------------------------------------------------------------
@app.route("/")
def index():
    if "user_id" in session:
        role = session.get("role")
        if role == "student":
            return redirect(url_for("dashboard"))
        if role == "teacher":
            return redirect(url_for("teacher"))
        if role == "admin":
            return redirect(url_for("admin"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        # Class 13: count the tries. Over a limit, refuse before the password is looked at.
        address = client_address()
        wait = LIMITER.seconds_to_wait(username, address)
        if wait:
            log(f"login throttled username={username!r} address={address} wait={wait}s")
            response = make_response(render_template(
                "login.html", error=f"Too many failed attempts. Try again in {wait} seconds."), 429)
            response.headers["Retry-After"] = str(wait)
            return response
        # Flaw #8 fix: parameterised query. The username goes in as data (%s),
        # never glued into the SQL. The password is checked below with Argon2.
        query = "SELECT id, username, role, password FROM users WHERE username = %s"
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(query, (username,))
            row = cur.fetchone()
        except Exception as e:
            # Keep the raw error visible - helps the SQLi session.
            error = f"Query error: {e}"
            row = None
        authenticated = False
        try:
            if row:
                stored = row["password"]
                if is_argon2_hash(stored):
                    try:
                        ph.verify(stored, password)
                        authenticated = True
                    except (VerificationError, InvalidHashError):
                        authenticated = False
                elif stored == password:
                    new_hash = ph.hash(password)
                    cur.execute(
                        "UPDATE users SET password = %s WHERE id = %s",
                        (new_hash, row["id"]),
                    )
                    authenticated = True
                    log(f"upgraded {row['username']} to argon2")
        finally:
            conn.close()
        if authenticated:
            LIMITER.record_success(username)
            session["user_id"] = row["id"]
            session["username"] = row["username"]
            session["role"] = row["role"]
            # Issue a weak JWT the dashboard uses to call the API.
            session["token"] = make_jwt({
                "user_id": row["id"], "username": row["username"], "role": row["role"],
            })
            log(f"login success user={row['username']} role={row['role']}")
            return redirect(url_for("index"))
        if not error:
            error = "Invalid credentials."
        LIMITER.record_failure(username, address)
        log(f"login failure username={username!r} address={address}")
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
def dashboard():
    if not login_required():
        return redirect(url_for("login"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT n.id, n.grade, n.comment, c.name AS class_name "
        "FROM notes n JOIN classes c ON c.id = n.class_id "
        "WHERE n.student_id = %s ORDER BY c.name",
        (session["user_id"],),
    )
    notes = cur.fetchall()
    conn.close()
    COMMENT_CIPHER.decrypt_rows(notes)
    return render_template("dashboard.html", notes=notes, token=session.get("token"))


@app.route("/api/notes/<int:note_id>")
def api_notes(note_id):
    ident = current_identity()
    if not ident:
        return jsonify({"error": "unauthorized"}), 401
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT n.id, n.student_id, n.class_id, n.grade, n.comment, "
        "u.username AS student, c.name AS class_name "
        "FROM notes n JOIN users u ON u.id = n.student_id "
        "JOIN classes c ON c.id = n.class_id WHERE n.id = %s",
        (note_id,),
    )
    note = cur.fetchone()
    conn.close()
    if not note:
        return jsonify({"error": "not found"}), 404

    # Flaw #7 fix: you may only read your OWN note.
    # Teachers and admins are allowed to read any note; a student is not.
    if note["student_id"] != ident["user_id"] and ident.get("role") not in ("teacher", "admin"):
        return jsonify({"error": "not found"}), 404

    note["comment"] = COMMENT_CIPHER.decrypt(note["id"], note["comment"])
    note["grade"] = float(note["grade"]) if note["grade"] is not None else None
    return jsonify(note)


@app.route("/teacher")
def teacher():
    if not login_required("teacher"):
        return redirect(url_for("login"))
    conn = get_db()
    cur = conn.cursor()
    # A teacher sees every class (no owner scoping - broken access control).
    cur.execute("SELECT id, name, teacher_id FROM classes ORDER BY name")
    classes = cur.fetchall()
    cur.execute(
        "SELECT n.id, n.grade, n.comment, n.student_id, n.class_id, "
        "u.username AS student, c.name AS class_name "
        "FROM notes n JOIN users u ON u.id = n.student_id "
        "JOIN classes c ON c.id = n.class_id ORDER BY c.name, u.username"
    )
    notes = cur.fetchall()
    cur.execute("SELECT id, username FROM users WHERE role = 'student' ORDER BY username")
    students = cur.fetchall()
    conn.close()
    COMMENT_CIPHER.decrypt_rows(notes)
    return render_template("teacher.html", classes=classes, notes=notes, students=students)


@app.route("/grades", methods=["POST"])
def grades():
    if not login_required("teacher"):
        return redirect(url_for("login"))
    raw_note_id = request.form.get("note_id", "").strip()
    try:
        note_id = int(raw_note_id) if raw_note_id else None
        if note_id is not None and note_id <= 0:
            raise ValueError
    except ValueError:
        abort(400)
    student_id = request.form.get("student_id")
    class_id = request.form.get("class_id")
    grade = request.form.get("grade")
    comment = request.form.get("comment", "")
    conn = get_db()
    try:
        with conn.cursor() as cur:
            if note_id is not None:
                stored = COMMENT_CIPHER.encrypt(note_id, comment)
                cur.execute(
                    "UPDATE notes SET grade = %s, comment = %s WHERE id = %s",
                    (grade, stored, note_id),
                )
            else:
                # Reserve the row ID before encryption. Never insert plaintext.
                cur.execute("SELECT nextval(pg_get_serial_sequence('notes', 'id')) AS id")
                note_id = cur.fetchone()["id"]
                stored = COMMENT_CIPHER.encrypt(note_id, comment)
                cur.execute(
                    "INSERT INTO notes (id, student_id, class_id, grade, comment) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (note_id, student_id, class_id, grade, stored),
                )
    finally:
        conn.close()
    log(f"grade write by {session.get('username')} note_id={note_id}")
    return redirect(url_for("teacher"))


@app.route("/export.csv")
def export_csv():
    if not login_required("teacher"):
        return redirect(url_for("login"))
    class_id = request.args.get("class_id")
    conn = get_db()
    cur = conn.cursor()
    if class_id:
        cur.execute(
            "SELECT n.id, u.username AS student, c.name AS class, n.grade, n.comment "
            "FROM notes n JOIN users u ON u.id = n.student_id "
            "JOIN classes c ON c.id = n.class_id WHERE n.class_id = %s "
            "ORDER BY u.username",
            (class_id,),
        )
    else:
        cur.execute(
            "SELECT n.id, u.username AS student, c.name AS class, n.grade, n.comment "
            "FROM notes n JOIN users u ON u.id = n.student_id "
            "JOIN classes c ON c.id = n.class_id ORDER BY c.name, u.username"
        )
    rows = cur.fetchall()
    conn.close()
    COMMENT_CIPHER.decrypt_rows(rows)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["student", "class", "grade", "comment"])
    for r in rows:
        writer.writerow([r["student"], r["class"], r["grade"], r["comment"]])
    return Response(
        CSV_INTEGRITY.sign(buf.getvalue().encode("utf-8")), mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=grades.csv",
                 "Cache-Control": "no-store"},
    )


@app.route("/verify-export", methods=["GET", "POST"])
def verify_export():
    if not login_required("teacher"):
        return redirect(url_for("login"))
    if request.method == "GET":
        return render_template("verify_export.html", result=None)
    # Bound the full multipart request before Flask parses the uploaded file.
    if request.content_length is None:
        return render_template("verify_export.html", result="missing"), 400
    if request.content_length > MAX_EXPORT_UPLOAD + 64 * 1024:
        abort(413)
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return render_template("verify_export.html", result="missing"), 400
    data = uploaded.stream.read(MAX_EXPORT_UPLOAD + 1)
    if len(data) > MAX_EXPORT_UPLOAD:
        abort(413)
    try:
        CSV_INTEGRITY.verify(data)
    except CsvIntegrityError:
        return render_template("verify_export.html", result="invalid"), 400
    return render_template("verify_export.html", result="valid")


@app.route("/admin")
def admin():
    if not login_required("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, username, role, teacher_id FROM users ORDER BY id")
    users = cur.fetchall()
    cur.execute("SELECT id, name, teacher_id FROM classes ORDER BY id")
    classes = cur.fetchall()
    conn.close()
    return render_template("admin.html", users=users, classes=classes,
                           ping_result=request.args.get("ping_result"))


@app.route("/admin/ping", methods=["POST"])
def admin_ping():
    # Flaw #9 fixed: no shell, host is one argument. Flaw #11 fixed: check_csrf() runs first.
    if not login_required("admin"):
        return redirect(url_for("login"))
    host = request.form.get("host", "")
    try:
        result = subprocess.run(
            ["ping", "-c", "1", host],
            capture_output=True, text=True, timeout=10,
        )
        output = result.stdout + result.stderr
    except Exception as e:
        output = str(e)
    log(f"admin ping host={host!r}")
    return render_template("admin.html", users=_all_users(), classes=_all_classes(),
                           ping_result=output)


def _all_users():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, username, role, teacher_id FROM users ORDER BY id")
    rows = cur.fetchall()
    conn.close()
    return rows


def _all_classes():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, name, teacher_id FROM classes ORDER BY id")
    rows = cur.fetchall()
    conn.close()
    return rows


@app.route("/admin/users", methods=["POST"])
def admin_users():
    if not login_required("admin"):
        return redirect(url_for("login"))
    action = request.form.get("action")
    conn = get_db()
    cur = conn.cursor()
    if action == "create":
        cur.execute(
            "INSERT INTO users (username, password, role, teacher_id) "
            "VALUES (%s, %s, %s, %s)",
            (request.form.get("username"), request.form.get("password"),
             request.form.get("role", "student"), None),
        )
    elif action == "delete":
        cur.execute("DELETE FROM users WHERE id = %s", (request.form.get("user_id"),))
    conn.close()
    return redirect(url_for("admin"))


@app.route("/healthz")
def healthz():
    try:
        conn = get_db()
        conn.close()
        return "ok", 200
    except Exception as e:
        return f"db error: {e}", 500


if __name__ == "__main__":
    # Plain HTTP on purpose (flaw #3). Nginx + TLS is added in a later lab.
    app.run(host="0.0.0.0", port=5000, debug=True)
