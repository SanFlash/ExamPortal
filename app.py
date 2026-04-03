#!/usr/bin/env python3
"""
School Examination Portal — Single-file, zero-dependency implementation.
Uses: Python stdlib only (sqlite3, http.server, json, hashlib, uuid, base64)
Run:  python3 app.py
Open: http://localhost:8000

Default logins:
  admin@school.com   / Admin123
  teacher@school.com / Teacher123
  student@school.com / Student123
"""

import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from typing import Any

# ─────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────
PORT      = 8000
DB_FILE   = "exam_portal.db"
SECRET    = "exam_portal_secret_key_change_in_prod_2024"
TOKEN_TTL = 60 * 60 * 8   # 8 hours

# ─────────────────────────────────────────────────────────────
# DATABASE
# ─────────────────────────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

_db_lock = threading.Lock()

def db_exec(sql, params=(), fetchone=False, fetchall=False, commit=False):
    with _db_lock:
        conn = get_db()
        try:
            cur = conn.execute(sql, params)
            if commit:
                conn.commit()
                return cur.lastrowid
            if fetchone:
                row = cur.fetchone()
                return dict(row) if row else None
            if fetchall:
                rows = cur.fetchall()
                return [dict(r) for r in rows]
        finally:
            conn.close()

def init_db():
    with _db_lock:
        conn = get_db()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'student',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS subjects (
            id TEXT PRIMARY KEY,
            name TEXT UNIQUE NOT NULL,
            code TEXT UNIQUE NOT NULL
        );

        CREATE TABLE IF NOT EXISTS questions (
            id TEXT PRIMARY KEY,
            subject_id TEXT,
            created_by TEXT NOT NULL,
            text TEXT NOT NULL,
            explanation TEXT,
            difficulty TEXT NOT NULL DEFAULT 'medium',
            marks REAL NOT NULL DEFAULT 1,
            negative_marks REAL NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(subject_id) REFERENCES subjects(id),
            FOREIGN KEY(created_by) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS question_options (
            id TEXT PRIMARY KEY,
            question_id TEXT NOT NULL,
            option_text TEXT NOT NULL,
            is_correct INTEGER NOT NULL DEFAULT 0,
            display_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(question_id) REFERENCES questions(id)
        );

        CREATE TABLE IF NOT EXISTS exams (
            id TEXT PRIMARY KEY,
            created_by TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            instructions TEXT,
            status TEXT NOT NULL DEFAULT 'draft',
            duration_minutes INTEGER NOT NULL DEFAULT 60,
            total_marks REAL NOT NULL DEFAULT 0,
            passing_marks REAL NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 1,
            randomize_questions INTEGER NOT NULL DEFAULT 1,
            negative_marking INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(created_by) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS exam_questions (
            id TEXT PRIMARY KEY,
            exam_id TEXT NOT NULL,
            question_id TEXT NOT NULL,
            marks REAL,
            display_order INTEGER NOT NULL DEFAULT 0,
            UNIQUE(exam_id, question_id),
            FOREIGN KEY(exam_id) REFERENCES exams(id),
            FOREIGN KEY(question_id) REFERENCES questions(id)
        );

        CREATE TABLE IF NOT EXISTS attempts (
            id TEXT PRIMARY KEY,
            exam_id TEXT NOT NULL,
            student_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_progress',
            started_at TEXT,
            submitted_at TEXT,
            time_remaining_sec INTEGER,
            current_question_idx INTEGER DEFAULT 0,
            FOREIGN KEY(exam_id) REFERENCES exams(id),
            FOREIGN KEY(student_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS attempt_responses (
            id TEXT PRIMARY KEY,
            attempt_id TEXT NOT NULL,
            question_id TEXT NOT NULL,
            selected_option_ids TEXT NOT NULL DEFAULT '[]',
            is_marked_review INTEGER NOT NULL DEFAULT 0,
            is_visited INTEGER NOT NULL DEFAULT 0,
            time_spent_sec INTEGER DEFAULT 0,
            saved_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(attempt_id, question_id),
            FOREIGN KEY(attempt_id) REFERENCES attempts(id)
        );

        CREATE TABLE IF NOT EXISTS results (
            id TEXT PRIMARY KEY,
            attempt_id TEXT UNIQUE NOT NULL,
            exam_id TEXT NOT NULL,
            student_id TEXT NOT NULL,
            total_marks REAL NOT NULL DEFAULT 0,
            obtained_marks REAL NOT NULL DEFAULT 0,
            correct_count INTEGER NOT NULL DEFAULT 0,
            wrong_count INTEGER NOT NULL DEFAULT 0,
            skipped_count INTEGER NOT NULL DEFAULT 0,
            percentage REAL NOT NULL DEFAULT 0,
            rank INTEGER,
            is_passed INTEGER NOT NULL DEFAULT 0,
            evaluated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(attempt_id) REFERENCES attempts(id)
        );

        CREATE TABLE IF NOT EXISTS result_details (
            id TEXT PRIMARY KEY,
            result_id TEXT NOT NULL,
            question_id TEXT NOT NULL,
            selected_option_ids TEXT NOT NULL DEFAULT '[]',
            correct_option_ids TEXT NOT NULL DEFAULT '[]',
            is_correct INTEGER NOT NULL DEFAULT 0,
            marks_awarded REAL NOT NULL DEFAULT 0,
            FOREIGN KEY(result_id) REFERENCES results(id)
        );

        CREATE TABLE IF NOT EXISTS proctoring_violations (
            id TEXT PRIMARY KEY,
            attempt_id TEXT NOT NULL,
            violation_type TEXT NOT NULL,
            description TEXT,
            occurred_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(attempt_id) REFERENCES attempts(id)
        );
        """)
        conn.commit()

        # Seed data
        admin_id   = str(uuid.uuid4())
        teacher_id = str(uuid.uuid4())
        student_id = str(uuid.uuid4())
        student2_id = str(uuid.uuid4())

        for uid, email, name, role, pw in [
            (admin_id,   "admin@school.com",   "Admin User",    "admin",   "Admin123"),
            (teacher_id, "teacher@school.com", "Jane Teacher",  "teacher", "Teacher123"),
            (student_id, "student@school.com", "Alice Student", "student", "Student123"),
            (student2_id,"student2@school.com","Bob Student",   "student", "Student123"),
        ]:
            existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            if not existing:
                conn.execute(
                    "INSERT INTO users(id,email,password_hash,full_name,role) VALUES(?,?,?,?,?)",
                    (uid, email, hash_password(pw), name, role)
                )

        # Subjects
        for sid, name, code in [
            (str(uuid.uuid4()), "Mathematics",      "MATH"),
            (str(uuid.uuid4()), "Physics",          "PHY"),
            (str(uuid.uuid4()), "Computer Science", "CS"),
        ]:
            if not conn.execute("SELECT id FROM subjects WHERE code=?", (code,)).fetchone():
                conn.execute("INSERT INTO subjects(id,name,code) VALUES(?,?,?)", (sid,name,code))

        conn.commit()

        # Seed sample questions + exam if none exist
        t = conn.execute("SELECT id FROM users WHERE role='teacher' LIMIT 1").fetchone()
        if t and not conn.execute("SELECT id FROM questions LIMIT 1").fetchone():
            _seed_questions_and_exam(conn, t["id"])

        conn.close()

def _seed_questions_and_exam(conn, teacher_id):
    questions_data = [
        ("What is 2 + 2?",            [("3",False),("4",True),("5",False),("6",False)],  "easy",   1),
        ("What is the capital of France?", [("Berlin",False),("Madrid",False),("Paris",True),("Rome",False)], "easy", 1),
        ("Which planet is closest to the Sun?", [("Venus",False),("Earth",False),("Mars",False),("Mercury",True)], "medium", 2),
        ("What is 15% of 200?",        [("25",False),("30",True),("35",False),("40",False)], "medium", 2),
        ("What does HTML stand for?",  [("HyperText Markup Language",True),("HighText Machine Language",False),("HyperText Machine Language",False),("None",False)], "easy", 1),
        ("Which data structure uses LIFO?", [("Queue",False),("Stack",True),("Linked List",False),("Tree",False)], "medium", 2),
        ("What is the speed of light?", [("3×10⁸ m/s",True),("3×10⁶ m/s",False),("3×10¹⁰ m/s",False),("3×10⁴ m/s",False)], "hard", 3),
        ("What is Newton's 2nd Law?",  [("F=ma",True),("E=mc²",False),("F=mv",False),("P=mv",False)], "medium", 2),
        ("What is a binary search time complexity?", [("O(n)",False),("O(log n)",True),("O(n²)",False),("O(1)",False)], "hard", 3),
        ("Which language runs in a web browser?", [("Python",False),("Java",False),("JavaScript",True),("C++",False)], "easy", 1),
    ]

    q_ids = []
    for text, options, diff, marks in questions_data:
        qid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO questions(id,created_by,text,difficulty,marks) VALUES(?,?,?,?,?)",
            (qid, teacher_id, text, diff, marks)
        )
        for i, (opt_text, is_correct) in enumerate(options):
            conn.execute(
                "INSERT INTO question_options(id,question_id,option_text,is_correct,display_order) VALUES(?,?,?,?,?)",
                (str(uuid.uuid4()), qid, opt_text, 1 if is_correct else 0, i)
            )
        q_ids.append((qid, marks))

    # Create a sample exam
    exam_id = str(uuid.uuid4())
    total = sum(m for _, m in q_ids)
    conn.execute(
        "INSERT INTO exams(id,created_by,title,description,instructions,status,duration_minutes,total_marks,passing_marks,max_attempts) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (exam_id, teacher_id, "General Knowledge Quiz",
         "A sample exam covering mathematics, science, and computing.",
         "Read each question carefully. You have 30 minutes. Each correct answer earns full marks.",
         "published", 30, total, total * 0.4, 3)
    )
    for i, (qid, marks) in enumerate(q_ids):
        conn.execute(
            "INSERT INTO exam_questions(id,exam_id,question_id,marks,display_order) VALUES(?,?,?,?,?)",
            (str(uuid.uuid4()), exam_id, qid, marks, i)
        )
    conn.commit()

# ─────────────────────────────────────────────────────────────
# AUTH
# ─────────────────────────────────────────────────────────────

def hash_password(pw: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), SECRET.encode(), 260000).hex()

def verify_password(pw: str, hashed: str) -> bool:
    return hmac.compare_digest(hash_password(pw), hashed)

def make_token(user_id: str, role: str) -> str:
    payload = json.dumps({"sub": user_id, "role": role, "exp": int(time.time()) + TOKEN_TTL})
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()

def verify_token(token: str) -> dict | None:
    try:
        decoded = base64.urlsafe_b64decode(token.encode()).decode()
        payload_str, sig = decoded.rsplit("|", 1)
        expected = hmac.new(SECRET.encode(), payload_str.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(payload_str)
        if payload["exp"] < time.time():
            return None
        return payload
    except Exception:
        return None

# ─────────────────────────────────────────────────────────────
# SCORING ENGINE
# ─────────────────────────────────────────────────────────────

def evaluate_attempt(attempt_id: str):
    attempt = db_exec("SELECT * FROM attempts WHERE id=?", (attempt_id,), fetchone=True)
    if not attempt:
        return None
    exam = db_exec("SELECT * FROM exams WHERE id=?", (attempt["exam_id"],), fetchone=True)
    aq   = db_exec("SELECT question_id FROM attempt_responses WHERE attempt_id=? OR attempt_id IN (SELECT id FROM attempts WHERE id=?)", (attempt_id, attempt_id), fetchall=True)

    # Get all questions for this attempt
    eq_rows = db_exec(
        "SELECT eq.question_id, eq.marks FROM exam_questions eq WHERE eq.exam_id=?",
        (attempt["exam_id"],), fetchall=True
    )
    responses = db_exec("SELECT * FROM attempt_responses WHERE attempt_id=?", (attempt_id,), fetchall=True)
    resp_map = {r["question_id"]: r for r in responses}

    obtained = 0.0
    correct_count = wrong_count = skipped_count = 0
    details = []

    for eq in eq_rows:
        qid   = eq["question_id"]
        marks = float(eq["marks"] or 1)
        q     = db_exec("SELECT negative_marks FROM questions WHERE id=?", (qid,), fetchone=True)
        neg   = float(q["negative_marks"]) if q else 0

        correct_opts = db_exec(
            "SELECT id FROM question_options WHERE question_id=? AND is_correct=1", (qid,), fetchall=True
        )
        correct_ids = {o["id"] for o in correct_opts}

        resp = resp_map.get(qid)
        selected_ids = set(json.loads(resp["selected_option_ids"])) if resp and resp["selected_option_ids"] else set()

        awarded = 0.0
        is_correct = False

        if not selected_ids:
            skipped_count += 1
        elif selected_ids == correct_ids:
            awarded = marks
            obtained += marks
            correct_count += 1
            is_correct = True
        else:
            wrong_count += 1
            if exam["negative_marking"]:
                awarded = -neg
                obtained -= neg

        details.append({
            "id": str(uuid.uuid4()),
            "question_id": qid,
            "selected_option_ids": json.dumps(list(selected_ids)),
            "correct_option_ids":  json.dumps(list(correct_ids)),
            "is_correct": 1 if is_correct else 0,
            "marks_awarded": round(awarded, 2),
        })

    total_marks = float(exam["total_marks"])
    percentage  = round((obtained / total_marks * 100) if total_marks > 0 else 0, 2)
    is_passed   = obtained >= float(exam["passing_marks"])

    result_id = str(uuid.uuid4())
    db_exec("DELETE FROM results WHERE attempt_id=?", (attempt_id,), commit=True)
    db_exec(
        "INSERT INTO results(id,attempt_id,exam_id,student_id,total_marks,obtained_marks,correct_count,wrong_count,skipped_count,percentage,is_passed) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (result_id, attempt_id, attempt["exam_id"], attempt["student_id"],
         total_marks, round(obtained, 2), correct_count, wrong_count, skipped_count, percentage, 1 if is_passed else 0),
        commit=True
    )
    db_exec("DELETE FROM result_details WHERE result_id=?", (result_id,), commit=True)
    for d in details:
        db_exec(
            "INSERT INTO result_details(id,result_id,question_id,selected_option_ids,correct_option_ids,is_correct,marks_awarded) VALUES(?,?,?,?,?,?,?)",
            (d["id"], result_id, d["question_id"], d["selected_option_ids"], d["correct_option_ids"], d["is_correct"], d["marks_awarded"]),
            commit=True
        )

    # Recompute ranks
    all_res = db_exec("SELECT id, obtained_marks FROM results WHERE exam_id=? ORDER BY obtained_marks DESC", (attempt["exam_id"],), fetchall=True)
    for i, r in enumerate(all_res):
        db_exec("UPDATE results SET rank=? WHERE id=?", (i+1, r["id"]), commit=True)

    return result_id

# ─────────────────────────────────────────────────────────────
# HTTP SERVER
# ─────────────────────────────────────────────────────────────

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # silence default logging

    def _get_token(self) -> dict | None:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return verify_token(auth[7:])
        # Also check cookie
        cookies = self.headers.get("Cookie", "")
        for part in cookies.split(";"):
            part = part.strip()
            if part.startswith("token="):
                return verify_token(part[6:])
        return None

    def _send(self, status: int, body: str, content_type="application/json", headers=None):
        enc = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", len(enc))
        self.send_header("Access-Control-Allow-Origin", "*")
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(enc)

    def _json(self, status: int, data: Any):
        self._send(status, json.dumps(data, default=str), "application/json")

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _parse_qs(self) -> dict:
        if "?" in self.path:
            return dict(urllib.parse.parse_qsl(self.path.split("?", 1)[1]))
        return {}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PATCH,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization,Content-Type")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        self._route("GET", path)

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        self._route("POST", path)

    def do_PATCH(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        self._route("PATCH", path)

    def do_DELETE(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        self._route("DELETE", path)

    def _route(self, method, path):
        try:
            # Static HTML pages
            if method == "GET" and path in ("/", "/login"):
                return self._send(200, PAGE_LOGIN, "text/html")
            if method == "GET" and path == "/register":
                return self._send(200, PAGE_REGISTER, "text/html")
            if method == "GET" and path == "/dashboard":
                return self._send(200, PAGE_DASHBOARD, "text/html")
            if method == "GET" and path == "/exam":
                return self._send(200, PAGE_EXAM, "text/html")
            if method == "GET" and path == "/result":
                return self._send(200, PAGE_RESULT, "text/html")
            if method == "GET" and path == "/admin":
                return self._send(200, PAGE_ADMIN, "text/html")

            # API routes
            if path == "/api/auth/register" and method == "POST":
                return self._api_register()
            if path == "/api/auth/login" and method == "POST":
                return self._api_login()
            if path == "/api/auth/me" and method == "GET":
                return self._api_me()

            if path == "/api/exams" and method == "GET":
                return self._api_exams_list()
            if path == "/api/exams" and method == "POST":
                return self._api_exams_create()
            if re.match(r"^/api/exams/[^/]+$", path) and method == "GET":
                return self._api_exam_get(path.split("/")[-1])
            if re.match(r"^/api/exams/[^/]+$", path) and method == "PATCH":
                return self._api_exam_update(path.split("/")[-1])
            if re.match(r"^/api/exams/[^/]+/questions$", path) and method == "GET":
                return self._api_exam_questions(path.split("/")[-2])
            if re.match(r"^/api/exams/[^/]+/questions$", path) and method == "POST":
                return self._api_exam_add_questions(path.split("/")[-2])

            if path == "/api/questions" and method == "GET":
                return self._api_questions_list()
            if path == "/api/questions" and method == "POST":
                return self._api_questions_create()
            if re.match(r"^/api/questions/[^/]+$", path) and method == "DELETE":
                return self._api_question_delete(path.split("/")[-1])

            if path == "/api/attempts/start" and method == "POST":
                return self._api_attempt_start()
            if path == "/api/attempts/save" and method == "POST":
                return self._api_attempt_save()
            if path == "/api/attempts/submit" and method == "POST":
                return self._api_attempt_submit()
            if path == "/api/attempts/review" and method == "POST":
                return self._api_attempt_review()
            if re.match(r"^/api/attempts/[^/]+/palette$", path) and method == "GET":
                return self._api_attempt_palette(path.split("/")[-2])

            if path == "/api/results/me" and method == "GET":
                return self._api_results_me()
            if re.match(r"^/api/results/[^/]+$", path) and method == "GET":
                return self._api_result_get(path.split("/")[-1])
            if re.match(r"^/api/results/exam/[^/]+$", path) and method == "GET":
                return self._api_exam_results(path.split("/")[-1])

            if path == "/api/users" and method == "GET":
                return self._api_users_list()
            if path == "/api/analytics/overview" and method == "GET":
                return self._api_analytics_overview()
            if re.match(r"^/api/analytics/student/[^/]+$", path) and method == "GET":
                return self._api_student_analytics(path.split("/")[-1])

            if path == "/api/proctoring/violation" and method == "POST":
                return self._api_violation()

            self._json(404, {"error": "Not found", "path": path})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json(500, {"error": str(e)})

    # ── Auth ──────────────────────────────────────────────────

    def _api_register(self):
        b = self._read_body()
        email = (b.get("email") or "").strip().lower()
        pw    = b.get("password") or ""
        name  = (b.get("full_name") or "").strip()
        role  = b.get("role", "student")

        if not email or not pw or not name:
            return self._json(400, {"error": "email, password, full_name required"})
        if len(pw) < 6:
            return self._json(400, {"error": "Password must be at least 6 characters"})
        if role not in ("student", "teacher", "admin"):
            return self._json(400, {"error": "Invalid role"})
        if db_exec("SELECT id FROM users WHERE email=?", (email,), fetchone=True):
            return self._json(409, {"error": "Email already registered"})

        uid = str(uuid.uuid4())
        db_exec(
            "INSERT INTO users(id,email,password_hash,full_name,role) VALUES(?,?,?,?,?)",
            (uid, email, hash_password(pw), name, role), commit=True
        )
        user = db_exec("SELECT id,email,full_name,role FROM users WHERE id=?", (uid,), fetchone=True)
        token = make_token(uid, role)
        self._json(201, {"user": user, "token": token})

    def _api_login(self):
        b = self._read_body()
        email = (b.get("email") or "").strip().lower()
        pw    = b.get("password") or ""
        user  = db_exec("SELECT * FROM users WHERE email=?", (email,), fetchone=True)
        if not user or not verify_password(pw, user["password_hash"]):
            return self._json(401, {"error": "Invalid email or password"})
        if not user["is_active"]:
            return self._json(403, {"error": "Account deactivated"})
        token = make_token(user["id"], user["role"])
        self._json(200, {
            "user": {k: user[k] for k in ("id","email","full_name","role")},
            "token": token
        })

    def _api_me(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        user = db_exec("SELECT id,email,full_name,role FROM users WHERE id=?", (payload["sub"],), fetchone=True)
        if not user:
            return self._json(401, {"error": "User not found"})
        self._json(200, {"user": user})

    # ── Questions ─────────────────────────────────────────────

    def _api_questions_list(self):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        qs = self._parse_qs()
        sql = "SELECT q.*, u.full_name as author FROM questions q JOIN users u ON q.created_by=u.id WHERE q.is_active=1"
        params = []
        if qs.get("difficulty"):
            sql += " AND q.difficulty=?"
            params.append(qs["difficulty"])
        if qs.get("search"):
            sql += " AND q.text LIKE ?"
            params.append(f"%{qs['search']}%")
        sql += " ORDER BY q.created_at DESC"
        questions = db_exec(sql, params, fetchall=True)
        for q in questions:
            q["options"] = db_exec(
                "SELECT * FROM question_options WHERE question_id=? ORDER BY display_order", (q["id"],), fetchall=True
            )
        self._json(200, {"data": questions, "total": len(questions)})

    def _api_questions_create(self):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        b = self._read_body()
        text    = (b.get("text") or "").strip()
        options = b.get("options", [])
        if not text:
            return self._json(400, {"error": "Question text required"})
        if len(options) < 2:
            return self._json(400, {"error": "At least 2 options required"})
        if not any(o.get("is_correct") for o in options):
            return self._json(400, {"error": "At least one correct option required"})

        qid = str(uuid.uuid4())
        db_exec(
            "INSERT INTO questions(id,created_by,text,difficulty,marks,negative_marks,explanation) VALUES(?,?,?,?,?,?,?)",
            (qid, payload["sub"], text, b.get("difficulty","medium"),
             float(b.get("marks",1)), float(b.get("negative_marks",0)),
             b.get("explanation")), commit=True
        )
        for i, opt in enumerate(options):
            db_exec(
                "INSERT INTO question_options(id,question_id,option_text,is_correct,display_order) VALUES(?,?,?,?,?)",
                (str(uuid.uuid4()), qid, opt["option_text"], 1 if opt.get("is_correct") else 0, i), commit=True
            )
        q = db_exec("SELECT * FROM questions WHERE id=?", (qid,), fetchone=True)
        q["options"] = db_exec("SELECT * FROM question_options WHERE question_id=?", (qid,), fetchall=True)
        self._json(201, q)

    def _api_question_delete(self, qid):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        db_exec("UPDATE questions SET is_active=0 WHERE id=?", (qid,), commit=True)
        self._json(200, {"success": True})

    # ── Exams ─────────────────────────────────────────────────

    def _api_exams_list(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        if payload["role"] in ("admin","teacher"):
            exams = db_exec("SELECT e.*, u.full_name as author FROM exams e JOIN users u ON e.created_by=u.id ORDER BY e.created_at DESC", fetchall=True)
        else:
            exams = db_exec("SELECT e.*, u.full_name as author FROM exams e JOIN users u ON e.created_by=u.id WHERE e.status='published' ORDER BY e.created_at DESC", fetchall=True)
        for e in exams:
            cnt = db_exec("SELECT COUNT(*) as c FROM exam_questions WHERE exam_id=?", (e["id"],), fetchone=True)
            e["question_count"] = cnt["c"] if cnt else 0
        self._json(200, {"data": exams})

    def _api_exams_create(self):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        b = self._read_body()
        title = (b.get("title") or "").strip()
        if not title:
            return self._json(400, {"error": "Title required"})
        eid = str(uuid.uuid4())
        db_exec(
            "INSERT INTO exams(id,created_by,title,description,instructions,duration_minutes,passing_marks,max_attempts,randomize_questions,negative_marking) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (eid, payload["sub"], title, b.get("description"), b.get("instructions"),
             int(b.get("duration_minutes",60)), float(b.get("passing_marks",0)),
             int(b.get("max_attempts",1)), 1 if b.get("randomize_questions",True) else 0,
             1 if b.get("negative_marking") else 0), commit=True
        )
        exam = db_exec("SELECT * FROM exams WHERE id=?", (eid,), fetchone=True)
        self._json(201, exam)

    def _api_exam_get(self, eid):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        exam = db_exec("SELECT * FROM exams WHERE id=?", (eid,), fetchone=True)
        if not exam:
            return self._json(404, {"error": "Exam not found"})
        cnt = db_exec("SELECT COUNT(*) as c FROM exam_questions WHERE exam_id=?", (eid,), fetchone=True)
        exam["question_count"] = cnt["c"] if cnt else 0
        self._json(200, exam)

    def _api_exam_update(self, eid):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        b = self._read_body()
        allowed = ["title","description","instructions","status","duration_minutes","passing_marks","negative_marking"]
        sets = ", ".join(f"{k}=?" for k in b if k in allowed)
        vals = [b[k] for k in b if k in allowed]
        if sets:
            db_exec(f"UPDATE exams SET {sets} WHERE id=?", vals + [eid], commit=True)
        # Recompute total marks if questions changed
        res = db_exec("SELECT SUM(COALESCE(eq.marks, q.marks)) as total FROM exam_questions eq JOIN questions q ON eq.question_id=q.id WHERE eq.exam_id=?", (eid,), fetchone=True)
        if res:
            db_exec("UPDATE exams SET total_marks=? WHERE id=?", (res["total"] or 0, eid), commit=True)
        exam = db_exec("SELECT * FROM exams WHERE id=?", (eid,), fetchone=True)
        self._json(200, exam)

    def _api_exam_questions(self, eid):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        import random as _random
        exam = db_exec("SELECT * FROM exams WHERE id=?", (eid,), fetchone=True)
        if not exam:
            return self._json(404, {"error": "Exam not found"})
        rows = db_exec(
            "SELECT q.*, eq.marks as exam_marks, eq.display_order FROM questions q JOIN exam_questions eq ON q.id=eq.question_id WHERE eq.exam_id=? AND q.is_active=1 ORDER BY eq.display_order",
            (eid,), fetchall=True
        )
        if exam["randomize_questions"]:
            _random.shuffle(rows)
        for i, q in enumerate(rows):
            q["palette_order"] = i
            opts = db_exec("SELECT id,option_text,display_order FROM question_options WHERE question_id=? ORDER BY display_order", (q["id"],), fetchall=True)
            _random.shuffle(opts)
            q["options"] = opts
        self._json(200, {"data": rows})

    def _api_exam_add_questions(self, eid):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        b = self._read_body()
        qids = b.get("question_ids", [])
        added = 0
        for qid in qids:
            q = db_exec("SELECT marks FROM questions WHERE id=?", (qid,), fetchone=True)
            if not q: continue
            existing = db_exec("SELECT id FROM exam_questions WHERE exam_id=? AND question_id=?", (eid,qid), fetchone=True)
            if existing: continue
            cnt = db_exec("SELECT COUNT(*) as c FROM exam_questions WHERE exam_id=?", (eid,), fetchone=True)
            order = cnt["c"] if cnt else 0
            db_exec("INSERT INTO exam_questions(id,exam_id,question_id,marks,display_order) VALUES(?,?,?,?,?)",
                    (str(uuid.uuid4()), eid, qid, q["marks"], order), commit=True)
            added += 1
        # Update total marks
        res = db_exec("SELECT SUM(COALESCE(eq.marks, q.marks)) as total FROM exam_questions eq JOIN questions q ON eq.question_id=q.id WHERE eq.exam_id=?", (eid,), fetchone=True)
        db_exec("UPDATE exams SET total_marks=? WHERE id=?", (res["total"] or 0, eid), commit=True)
        self._json(200, {"success": True, "added": added})

    # ── Attempts ─────────────────────────────────────────────

    def _api_attempt_start(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        b = self._read_body()
        eid = b.get("exam_id")
        exam = db_exec("SELECT * FROM exams WHERE id=?", (eid,), fetchone=True)
        if not exam:
            return self._json(404, {"error": "Exam not found"})
        if payload["role"] == "student" and exam["status"] != "published":
            return self._json(403, {"error": "Exam not available"})

        # Check in-progress
        active = db_exec("SELECT * FROM attempts WHERE exam_id=? AND student_id=? AND status='in_progress'", (eid, payload["sub"]), fetchone=True)
        if active:
            elapsed = int(time.time() - datetime.fromisoformat(active["started_at"]).timestamp())
            remaining = max(0, exam["duration_minutes"] * 60 - elapsed)
            if active["time_remaining_sec"] is not None:
                remaining = active["time_remaining_sec"]
            return self._json(200, {"attempt_id": active["id"], "exam": exam, "resumed": True, "time_remaining_sec": remaining})

        # Check attempt limit
        done = db_exec("SELECT COUNT(*) as c FROM attempts WHERE exam_id=? AND student_id=? AND status IN ('submitted','timed_out')", (eid, payload["sub"]), fetchone=True)
        if done and done["c"] >= exam["max_attempts"]:
            return self._json(400, {"error": f"Maximum {exam['max_attempts']} attempt(s) reached"})

        aid = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        db_exec("INSERT INTO attempts(id,exam_id,student_id,status,started_at,time_remaining_sec) VALUES(?,?,?,?,?,?)",
                (aid, eid, payload["sub"], "in_progress", now, exam["duration_minutes"]*60), commit=True)
        self._json(200, {"attempt_id": aid, "exam": exam, "resumed": False, "time_remaining_sec": exam["duration_minutes"]*60})

    def _api_attempt_save(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        b = self._read_body()
        aid    = b.get("attempt_id")
        qid    = b.get("question_id")
        opts   = b.get("selected_option_ids", [])
        remaining = b.get("time_remaining_sec")
        idx    = b.get("current_question_idx")

        attempt = db_exec("SELECT * FROM attempts WHERE id=?", (aid,), fetchone=True)
        if not attempt or attempt["student_id"] != payload["sub"]:
            return self._json(403, {"error": "Forbidden"})
        if attempt["status"] != "in_progress":
            return self._json(400, {"error": "Attempt already ended"})

        db_exec(
            "INSERT INTO attempt_responses(id,attempt_id,question_id,selected_option_ids,is_visited,saved_at) VALUES(?,?,?,?,1,datetime('now')) ON CONFLICT(attempt_id,question_id) DO UPDATE SET selected_option_ids=excluded.selected_option_ids, is_visited=1, saved_at=excluded.saved_at",
            (str(uuid.uuid4()), aid, qid, json.dumps(opts)), commit=True
        )

        upd_fields, upd_vals = [], []
        if remaining is not None:
            upd_fields.append("time_remaining_sec=?"); upd_vals.append(remaining)
        if idx is not None:
            upd_fields.append("current_question_idx=?"); upd_vals.append(idx)
        if upd_fields:
            db_exec(f"UPDATE attempts SET {', '.join(upd_fields)} WHERE id=?", upd_vals+[aid], commit=True)

        # Auto-submit on timer expiry
        if remaining is not None and remaining <= 0:
            self._do_submit(aid, "timed_out")
            result_id = db_exec("SELECT id FROM results WHERE attempt_id=?", (aid,), fetchone=True)
            return self._json(200, {"saved": True, "auto_submitted": True, "result_id": result_id["id"] if result_id else None})

        self._json(200, {"saved": True, "auto_submitted": False})

    def _api_attempt_review(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        b = self._read_body()
        aid, qid, marked = b.get("attempt_id"), b.get("question_id"), b.get("marked", False)
        attempt = db_exec("SELECT student_id FROM attempts WHERE id=?", (aid,), fetchone=True)
        if not attempt or attempt["student_id"] != payload["sub"]:
            return self._json(403, {"error": "Forbidden"})
        db_exec(
            "INSERT INTO attempt_responses(id,attempt_id,question_id,selected_option_ids,is_marked_review) VALUES(?,?,?,'[]',?) ON CONFLICT(attempt_id,question_id) DO UPDATE SET is_marked_review=excluded.is_marked_review",
            (str(uuid.uuid4()), aid, qid, 1 if marked else 0), commit=True
        )
        self._json(200, {"success": True})

    def _api_attempt_palette(self, aid):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        attempt = db_exec("SELECT * FROM attempts WHERE id=?", (aid,), fetchone=True)
        if not attempt or attempt["student_id"] != payload["sub"]:
            return self._json(403, {"error": "Forbidden"})
        eq = db_exec("SELECT question_id, display_order FROM exam_questions WHERE exam_id=? ORDER BY display_order", (attempt["exam_id"],), fetchall=True)
        responses = db_exec("SELECT * FROM attempt_responses WHERE attempt_id=?", (aid,), fetchall=True)
        resp_map = {r["question_id"]: r for r in responses}
        palette = []
        for i, row in enumerate(eq):
            r = resp_map.get(row["question_id"], {})
            opts = json.loads(r.get("selected_option_ids","[]")) if r else []
            palette.append({
                "question_id":     row["question_id"],
                "display_order":   i,
                "is_visited":      r.get("is_visited", 0) if r else 0,
                "is_marked_review":r.get("is_marked_review", 0) if r else 0,
                "is_answered":     len(opts) > 0,
            })
        self._json(200, {"data": palette})

    def _api_attempt_submit(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        b = self._read_body()
        aid = b.get("attempt_id")
        attempt = db_exec("SELECT * FROM attempts WHERE id=?", (aid,), fetchone=True)
        if not attempt or attempt["student_id"] != payload["sub"]:
            return self._json(403, {"error": "Forbidden"})
        if attempt["status"] != "in_progress":
            return self._json(400, {"error": "Already submitted"})
        result_id = self._do_submit(aid, "submitted")
        self._json(200, {"success": True, "result_id": result_id})

    def _do_submit(self, aid, status):
        now = datetime.now(timezone.utc).isoformat()
        db_exec("UPDATE attempts SET status=?, submitted_at=? WHERE id=?", (status, now, aid), commit=True)
        return evaluate_attempt(aid)

    # ── Results ───────────────────────────────────────────────

    def _api_results_me(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        results = db_exec(
            "SELECT r.*, e.title as exam_title FROM results r JOIN exams e ON r.exam_id=e.id WHERE r.student_id=? ORDER BY r.evaluated_at DESC",
            (payload["sub"],), fetchall=True
        )
        self._json(200, {"data": results})

    def _api_result_get(self, rid):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        result = db_exec("SELECT r.*, e.title as exam_title FROM results r JOIN exams e ON r.exam_id=e.id WHERE r.id=?", (rid,), fetchone=True)
        if not result:
            return self._json(404, {"error": "Result not found"})
        if payload["role"] == "student" and result["student_id"] != payload["sub"]:
            return self._json(403, {"error": "Forbidden"})
        details = db_exec("SELECT * FROM result_details WHERE result_id=?", (rid,), fetchall=True)
        # Enrich with question text
        for d in details:
            q = db_exec("SELECT text FROM questions WHERE id=?", (d["question_id"],), fetchone=True)
            d["question_text"] = q["text"] if q else ""
        self._json(200, {"result": result, "details": details})

    def _api_exam_results(self, eid):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        results = db_exec(
            "SELECT r.*, u.full_name as student_name FROM results r JOIN users u ON r.student_id=u.id WHERE r.exam_id=? ORDER BY r.rank",
            (eid,), fetchall=True
        )
        self._json(200, {"data": results})

    # ── Users & Analytics ─────────────────────────────────────

    def _api_users_list(self):
        payload = self._get_token()
        if not payload or payload["role"] != "admin":
            return self._json(403, {"error": "Forbidden"})
        qs = self._parse_qs()
        sql = "SELECT id,email,full_name,role,is_active,created_at FROM users"
        params = []
        if qs.get("role"):
            sql += " WHERE role=?"
            params.append(qs["role"])
        sql += " ORDER BY created_at DESC"
        users = db_exec(sql, params, fetchall=True)
        self._json(200, {"data": users, "total": len(users)})

    def _api_analytics_overview(self):
        payload = self._get_token()
        if not payload or payload["role"] not in ("admin","teacher"):
            return self._json(403, {"error": "Forbidden"})
        totals = {
            "users":    (db_exec("SELECT COUNT(*) as c FROM users", fetchone=True) or {}).get("c", 0),
            "exams":    (db_exec("SELECT COUNT(*) as c FROM exams", fetchone=True) or {}).get("c", 0),
            "questions":(db_exec("SELECT COUNT(*) as c FROM questions WHERE is_active=1", fetchone=True) or {}).get("c", 0),
            "attempts": (db_exec("SELECT COUNT(*) as c FROM attempts", fetchone=True) or {}).get("c", 0),
            "results":  (db_exec("SELECT COUNT(*) as c FROM results", fetchone=True) or {}).get("c", 0),
        }
        recent = db_exec(
            "SELECT a.id, a.status, a.started_at, u.full_name, e.title FROM attempts a JOIN users u ON a.student_id=u.id JOIN exams e ON a.exam_id=e.id ORDER BY a.started_at DESC LIMIT 8",
            fetchall=True
        )
        self._json(200, {"totals": totals, "recent_attempts": recent})

    def _api_student_analytics(self, student_id):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        if payload["role"] == "student" and payload["sub"] != student_id:
            return self._json(403, {"error": "Forbidden"})
        results = db_exec(
            "SELECT r.*, e.title as exam_title FROM results r JOIN exams e ON r.exam_id=e.id WHERE r.student_id=? ORDER BY r.evaluated_at DESC",
            (student_id,), fetchall=True
        )
        if not results:
            return self._json(200, {"total_exams": 0, "summary": {}, "history": []})
        n = len(results)
        passed = sum(1 for r in results if r["is_passed"])
        avg_pct = sum(r["percentage"] for r in results) / n
        self._json(200, {
            "total_exams": n,
            "summary": {
                "passed": passed, "failed": n-passed,
                "pass_rate": round(passed/n*100, 1),
                "avg_percentage": round(avg_pct, 1),
            },
            "history": results,
        })

    # ── Proctoring ────────────────────────────────────────────

    def _api_violation(self):
        payload = self._get_token()
        if not payload:
            return self._json(401, {"error": "Not authenticated"})
        b = self._read_body()
        aid  = b.get("attempt_id")
        vtype = b.get("violation_type", "unknown")
        desc  = b.get("description", "")
        attempt = db_exec("SELECT student_id,status FROM attempts WHERE id=?", (aid,), fetchone=True)
        if not attempt or attempt["student_id"] != payload["sub"]:
            return self._json(403, {"error": "Forbidden"})
        if attempt["status"] != "in_progress":
            return self._json(200, {"success": True, "auto_submitted": False})

        db_exec("INSERT INTO proctoring_violations(id,attempt_id,violation_type,description) VALUES(?,?,?,?)",
                (str(uuid.uuid4()), aid, vtype, desc), commit=True)

        count = db_exec("SELECT COUNT(*) as c FROM proctoring_violations WHERE attempt_id=?", (aid,), fetchone=True)
        violation_count = count["c"] if count else 0

        MAX_VIOLATIONS = 3
        if violation_count >= MAX_VIOLATIONS:
            result_id = self._do_submit(aid, "submitted")
            return self._json(200, {"auto_submitted": True, "violation_count": violation_count, "result_id": result_id})

        self._json(200, {
            "auto_submitted": False,
            "violation_count": violation_count,
            "warnings_remaining": MAX_VIOLATIONS - violation_count,
        })


# ─────────────────────────────────────────────────────────────
# HTML PAGES  (all inline — no external files needed)
# ─────────────────────────────────────────────────────────────

_COMMON_CSS = """
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  :root{
    --blue:#2563eb;--blue-dark:#1d4ed8;--blue-light:#eff6ff;
    --green:#16a34a;--green-light:#f0fdf4;
    --red:#dc2626;--red-light:#fef2f2;
    --amber:#d97706;--amber-light:#fffbeb;
    --slate-50:#f8fafc;--slate-100:#f1f5f9;--slate-200:#e2e8f0;
    --slate-300:#cbd5e1;--slate-400:#94a3b8;--slate-500:#64748b;
    --slate-600:#475569;--slate-700:#334155;--slate-800:#1e293b;
    --slate-900:#0f172a;
    --radius:8px;--radius-lg:12px;--radius-xl:16px;
    --shadow:0 1px 3px rgba(0,0,0,.1);
    --shadow-md:0 4px 16px rgba(0,0,0,.1);
  }
  body{font-family:'Segoe UI',system-ui,sans-serif;background:var(--slate-50);color:var(--slate-900);line-height:1.6;min-height:100vh}
  a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}
  input,select,textarea{font-family:inherit}
  .btn{display:inline-flex;align-items:center;gap:6px;padding:9px 18px;border-radius:var(--radius);font-size:14px;font-weight:600;border:1px solid transparent;cursor:pointer;text-decoration:none;transition:all .15s;white-space:nowrap}
  .btn:hover{text-decoration:none;opacity:.9}
  .btn-primary{background:var(--blue);color:#fff;border-color:var(--blue)}
  .btn-primary:hover{background:var(--blue-dark)}
  .btn-secondary{background:#fff;color:var(--slate-700);border-color:var(--slate-300)}
  .btn-secondary:hover{background:var(--slate-50)}
  .btn-success{background:var(--green);color:#fff}
  .btn-danger{background:var(--red);color:#fff}
  .btn-ghost{background:transparent;color:var(--slate-500);border-color:transparent}
  .btn-ghost:hover{background:var(--slate-100)}
  .btn-sm{padding:6px 12px;font-size:13px}
  .btn-lg{padding:12px 24px;font-size:16px}
  .btn-full{width:100%;justify-content:center}
  .btn:disabled{opacity:.5;cursor:not-allowed}
  .card{background:#fff;border:1px solid var(--slate-200);border-radius:var(--radius-lg);box-shadow:var(--shadow)}
  .card-header{padding:18px 24px;border-bottom:1px solid var(--slate-200);display:flex;align-items:center;justify-content:space-between}
  .card-title{font-size:16px;font-weight:700}
  .card-body{padding:24px}
  .form-group{margin-bottom:18px}
  .form-label{display:block;font-size:13px;font-weight:600;color:var(--slate-500);margin-bottom:5px;text-transform:uppercase;letter-spacing:.04em}
  .form-control{display:block;width:100%;padding:10px 13px;border:1px solid var(--slate-300);border-radius:var(--radius);font-size:14px;color:var(--slate-900);background:#fff;transition:border-color .15s}
  .form-control:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 3px rgba(37,99,235,.1)}
  .form-control::placeholder{color:var(--slate-400)}
  textarea.form-control{resize:vertical;min-height:80px}
  .badge{display:inline-flex;align-items:center;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;letter-spacing:.05em;text-transform:uppercase}
  .badge-blue{background:var(--blue-light);color:var(--blue-dark)}
  .badge-green{background:var(--green-light);color:var(--green)}
  .badge-red{background:var(--red-light);color:var(--red)}
  .badge-amber{background:var(--amber-light);color:var(--amber)}
  .badge-slate{background:var(--slate-100);color:var(--slate-600)}
  .badge-draft{background:var(--slate-100);color:var(--slate-600)}
  .badge-published{background:var(--blue-light);color:var(--blue-dark)}
  .badge-easy{background:var(--green-light);color:var(--green)}
  .badge-medium{background:var(--amber-light);color:var(--amber)}
  .badge-hard{background:var(--red-light);color:var(--red)}
  .stats-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:16px;margin-bottom:28px}
  .stat-card{background:#fff;border:1px solid var(--slate-200);border-radius:var(--radius-lg);padding:20px;border-left:4px solid var(--blue)}
  .stat-label{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--slate-500);margin-bottom:4px}
  .stat-value{font-size:28px;font-weight:800;color:var(--slate-900)}
  .table-wrap{overflow-x:auto;border:1px solid var(--slate-200);border-radius:var(--radius-lg)}
  table{width:100%;border-collapse:collapse;font-size:14px}
  thead{background:var(--slate-50)}
  th{padding:11px 16px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--slate-500);text-align:left;border-bottom:1px solid var(--slate-200)}
  td{padding:13px 16px;border-bottom:1px solid var(--slate-100);vertical-align:middle}
  tr:last-child td{border-bottom:none}
  tr:hover td{background:var(--slate-50)}
  .nav{position:fixed;top:0;left:0;right:0;height:56px;background:#fff;border-bottom:1px solid var(--slate-200);display:flex;align-items:center;padding:0 24px;gap:8px;z-index:100;box-shadow:var(--shadow)}
  .nav-brand{font-size:18px;font-weight:800;color:var(--slate-900);margin-right:16px}
  .nav-brand span{color:var(--blue)}
  .nav-link{padding:6px 11px;border-radius:var(--radius);font-size:14px;font-weight:500;color:var(--slate-500);cursor:pointer;border:none;background:none}
  .nav-link:hover,.nav-link.active{color:var(--blue);background:var(--blue-light)}
  .nav-right{margin-left:auto;display:flex;align-items:center;gap:10px}
  .nav-user{font-size:13px;font-weight:600;color:var(--slate-600)}
  .main{margin-top:56px;padding:32px 24px;max-width:1100px;margin-left:auto;margin-right:auto}
  .page-header{display:flex;align-items:flex-start;justify-content:space-between;margin-bottom:28px;flex-wrap:wrap;gap:12px}
  .page-title{font-size:26px;font-weight:800;letter-spacing:-.5px}
  .page-sub{font-size:14px;color:var(--slate-500);margin-top:3px}
  .grid-2{display:grid;grid-template-columns:1fr 1fr;gap:20px}
  .grid-3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:16px}
  .grid-4{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
  .empty{text-align:center;padding:48px 24px;color:var(--slate-400)}
  .empty-icon{font-size:40px;margin-bottom:12px}
  .empty-title{font-size:16px;font-weight:600;margin-bottom:6px;color:var(--slate-600)}
  .flash{padding:12px 16px;border-radius:var(--radius);font-size:14px;font-weight:500;margin-bottom:16px;display:flex;align-items:center;justify-content:space-between}
  .flash-success{background:var(--green-light);color:var(--green);border:1px solid #86efac}
  .flash-error{background:var(--red-light);color:var(--red);border:1px solid #fca5a5}
  .flash-info{background:var(--blue-light);color:var(--blue-dark);border:1px solid #93c5fd}
  .progress{height:8px;background:var(--slate-200);border-radius:999px;overflow:hidden}
  .progress-bar{height:100%;background:var(--blue);border-radius:999px;transition:width .5s}
  .progress-bar.green{background:var(--green)}
  .progress-bar.red{background:var(--red)}
  .spinner{width:20px;height:20px;border:2px solid var(--slate-200);border-top-color:var(--blue);border-radius:50%;animation:spin .7s linear infinite;display:inline-block}
  @keyframes spin{to{transform:rotate(360deg)}}
  .modal-overlay{position:fixed;inset:0;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;z-index:1000;backdrop-filter:blur(4px)}
  .modal{background:#fff;border-radius:var(--radius-xl);padding:36px;max-width:480px;width:100%;box-shadow:var(--shadow-md)}
  .modal-title{font-size:20px;font-weight:700;margin-bottom:16px}
  select.form-control{appearance:none;background-image:url("data:image/svg+xml,%3csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3e%3cpath fill='%2394a3b8' d='M4 6l4 4 4-4'/%3e%3c/svg%3e");background-repeat:no-repeat;background-position:right 10px center;padding-right:32px}
  @media(max-width:768px){.grid-2,.grid-3,.grid-4{grid-template-columns:1fr}.main{padding:16px}.nav-link{display:none}.nav-link.active{display:block}}
</style>
"""

_COMMON_JS = """
<script>
const API = {
  token: localStorage.getItem('exam_token') || '',
  async req(method, path, body=null){
    const opts = {method, headers:{'Content-Type':'application/json','Authorization':'Bearer '+this.token}};
    if(body) opts.body = JSON.stringify(body);
    const r = await fetch(path, opts);
    const d = await r.json().catch(()=>({}));
    if(!r.ok) throw Object.assign(new Error(d.error||'Error'), {status:r.status, data:d});
    return d;
  },
  get:(p,q)=>API.req('GET', q?p+'?'+new URLSearchParams(q):p),
  post:(p,b)=>API.req('POST',p,b),
  patch:(p,b)=>API.req('PATCH',p,b),
  del:(p)=>API.req('DELETE',p),
};

function setToken(t){ API.token=t; localStorage.setItem('exam_token',t); }
function clearToken(){ API.token=''; localStorage.removeItem('exam_token'); }

function currentUser(){
  const t = API.token;
  if(!t) return null;
  try{
    const raw = atob(t.replace(/-/g,'+').replace(/_/g,'/'));
    const idx = raw.lastIndexOf('|');
    return JSON.parse(raw.substring(0,idx));
  }catch(e){ return null; }
}

function toast(msg, type='info', dur=3500){
  let wrap = document.getElementById('toasts');
  if(!wrap){ wrap=document.createElement('div'); wrap.id='toasts';
    Object.assign(wrap.style,{position:'fixed',bottom:'20px',right:'20px',display:'flex',flexDirection:'column',gap:'8px',zIndex:'9999'}); document.body.appendChild(wrap); }
  const el = document.createElement('div');
  el.className = 'flash flash-'+type;
  el.style.cssText='min-width:260px;max-width:380px;box-shadow:var(--shadow-md)';
  el.innerHTML = `<span>${msg}</span><button onclick="this.parentElement.remove()" style="background:none;border:none;cursor:pointer;font-size:16px;opacity:.6">✕</button>`;
  wrap.appendChild(el);
  setTimeout(()=>el.remove(), dur);
}

function redirectByRole(role){
  if(role==='admin'||role==='teacher') window.location='/admin';
  else window.location='/dashboard';
}

function requireAuth(){
  const u = currentUser();
  if(!u){ window.location='/login'; return null; }
  return u;
}
</script>
"""

PAGE_LOGIN = """<!DOCTYPE html>
<html><head><meta charset=UTF-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Login — ExamPortal</title>""" + _COMMON_CSS + """
<style>
body{display:flex;align-items:center;justify-content:center;min-height:100vh;background:linear-gradient(135deg,#eff6ff,#faf5ff)}
.auth-card{width:100%;max-width:420px;border-radius:var(--radius-xl);box-shadow:var(--shadow-md);overflow:hidden}
.auth-top{padding:36px 40px 24px;text-align:center;background:linear-gradient(135deg,#eff6ff,#faf5ff);border-bottom:1px solid var(--slate-200)}
.auth-logo{font-size:44px;margin-bottom:8px}
.auth-body{padding:32px 40px;background:#fff}
.auth-foot{padding:18px 40px;background:var(--slate-50);border-top:1px solid var(--slate-200);text-align:center;font-size:14px;color:var(--slate-500)}
</style></head><body>
<div class="auth-card">
  <div class="auth-top">
    <div class="auth-logo">🎓</div>
    <h1 style="font-size:22px;font-weight:800;margin-bottom:4px">ExamPortal</h1>
    <p style="font-size:14px;color:var(--slate-500)">Sign in to continue</p>
  </div>
  <div class="auth-body">
    <div id="msg"></div>
    <div class="form-group">
      <label class="form-label">Email</label>
      <input class="form-control" type=email id=email placeholder="admin@school.com" autocomplete=email />
    </div>
    <div class="form-group">
      <label class="form-label">Password</label>
      <input class="form-control" type=password id=password placeholder="••••••••" autocomplete=current-password />
    </div>
    <button class="btn btn-primary btn-full btn-lg" id=btn onclick=doLogin()>Sign In</button>
    <div style="margin-top:16px;padding:14px;background:var(--slate-50);border-radius:var(--radius);font-size:12px;color:var(--slate-500)">
      <strong>Demo accounts:</strong><br>
      admin@school.com / Admin123<br>
      teacher@school.com / Teacher123<br>
      student@school.com / Student123
    </div>
  </div>
  <div class="auth-foot">No account? <a href="/register">Create one</a></div>
</div>
""" + _COMMON_JS + """
<script>
document.getElementById('password').addEventListener('keydown', e=>{ if(e.key==='Enter') doLogin(); });

async function doLogin(){
  const btn=document.getElementById('btn');
  const email=document.getElementById('email').value.trim();
  const password=document.getElementById('password').value;
  if(!email||!password){ showMsg('Please enter email and password','error'); return; }
  btn.disabled=true; btn.innerHTML='<span class="spinner"></span> Signing in…';
  try{
    const data = await API.post('/api/auth/login',{email,password});
    setToken(data.token);
    redirectByRole(data.user.role);
  }catch(e){
    showMsg(e.message||'Login failed','error');
    btn.disabled=false; btn.textContent='Sign In';
  }
}

function showMsg(msg, type){
  const el=document.getElementById('msg');
  el.innerHTML=`<div class="flash flash-${type}" style="margin-bottom:16px">${msg}</div>`;
}
</script></body></html>"""

PAGE_REGISTER = """<!DOCTYPE html>
<html><head><meta charset=UTF-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Register — ExamPortal</title>""" + _COMMON_CSS + """
<style>
body{display:flex;align-items:center;justify-content:center;min-height:100vh;background:linear-gradient(135deg,#eff6ff,#faf5ff)}
.auth-card{width:100%;max-width:460px;border-radius:var(--radius-xl);box-shadow:var(--shadow-md);overflow:hidden}
.auth-top{padding:28px 40px 20px;text-align:center;background:linear-gradient(135deg,#eff6ff,#faf5ff);border-bottom:1px solid var(--slate-200)}
.auth-body{padding:28px 40px;background:#fff}
.auth-foot{padding:16px 40px;background:var(--slate-50);border-top:1px solid var(--slate-200);text-align:center;font-size:14px;color:var(--slate-500)}
.role-btn{flex:1;padding:12px;border:2px solid var(--slate-200);border-radius:var(--radius);cursor:pointer;text-align:center;font-size:14px;font-weight:600;transition:all .15s;background:#fff}
.role-btn.selected{border-color:var(--blue);background:var(--blue-light);color:var(--blue)}
</style></head><body>
<div class="auth-card">
  <div class="auth-top">
    <div style="font-size:36px;margin-bottom:6px">🎓</div>
    <h1 style="font-size:20px;font-weight:800;margin-bottom:3px">Create Account</h1>
    <p style="font-size:13px;color:var(--slate-500)">Join ExamPortal</p>
  </div>
  <div class="auth-body">
    <div id="msg"></div>
    <div class="form-group">
      <label class="form-label">Full Name</label>
      <input class="form-control" id=full_name placeholder="Your full name" />
    </div>
    <div class="form-group">
      <label class="form-label">Email</label>
      <input class="form-control" type=email id=email placeholder="you@example.com" />
    </div>
    <div class="form-group">
      <label class="form-label">Password</label>
      <input class="form-control" type=password id=password placeholder="Min 6 characters" />
    </div>
    <div class="form-group">
      <label class="form-label">I am a</label>
      <div style="display:flex;gap:10px">
        <div class="role-btn selected" id=rb-student onclick=selectRole('student')>👨‍🎓 Student</div>
        <div class="role-btn" id=rb-teacher onclick=selectRole('teacher')>👩‍🏫 Teacher</div>
      </div>
      <input type=hidden id=role value=student />
    </div>
    <button class="btn btn-primary btn-full btn-lg" id=btn onclick=doRegister()>Create Account</button>
  </div>
  <div class="auth-foot">Already have an account? <a href="/login">Sign in</a></div>
</div>
""" + _COMMON_JS + """
<script>
function selectRole(role){
  document.getElementById('role').value=role;
  ['student','teacher'].forEach(r=>{
    document.getElementById('rb-'+r).classList.toggle('selected', r===role);
  });
}

async function doRegister(){
  const btn=document.getElementById('btn');
  const full_name=document.getElementById('full_name').value.trim();
  const email=document.getElementById('email').value.trim();
  const password=document.getElementById('password').value;
  const role=document.getElementById('role').value;
  if(!full_name||!email||!password){showMsg('All fields required','error');return;}
  btn.disabled=true; btn.innerHTML='<span class="spinner"></span> Creating…';
  try{
    const data = await API.post('/api/auth/register',{full_name,email,password,role});
    setToken(data.token);
    redirectByRole(data.user.role);
  }catch(e){
    showMsg(e.message||'Registration failed','error');
    btn.disabled=false; btn.textContent='Create Account';
  }
}
function showMsg(msg,type){
  document.getElementById('msg').innerHTML=`<div class="flash flash-${type}" style="margin-bottom:14px">${msg}</div>`;
}
</script></body></html>"""

PAGE_DASHBOARD = """<!DOCTYPE html>
<html><head><meta charset=UTF-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Dashboard — ExamPortal</title>""" + _COMMON_CSS + """</head><body>
<nav class="nav">
  <span class="nav-brand">Exam<span>Portal</span></span>
  <button class="nav-link active">Dashboard</button>
  <button class="nav-link" onclick="window.location='/dashboard#results'" id=nav-results>Results</button>
  <div class="nav-right">
    <span class="nav-user" id=nav-name></span>
    <button class="btn btn-ghost btn-sm" onclick=logout()>Logout</button>
  </div>
</nav>
<main class="main">
  <div id=flash></div>
  <div class="page-header">
    <div><h1 class="page-title" id=greeting>Dashboard</h1>
    <p class="page-sub">Your available exams and recent results</p></div>
  </div>

  <div class="stats-grid" id=stats></div>

  <div class="grid-2" style="align-items:start">
    <div>
      <h2 style="font-size:17px;font-weight:700;margin-bottom:14px">📋 Available Exams</h2>
      <div id=exams-list></div>
    </div>
    <div>
      <h2 style="font-size:17px;font-weight:700;margin-bottom:14px">🏆 Recent Results</h2>
      <div id=results-list></div>
    </div>
  </div>
</main>
""" + _COMMON_JS + """
<script>
const user = requireAuth();
if(user && (user.role==='admin'||user.role==='teacher')) window.location='/admin';

document.getElementById('nav-name').textContent = user?.role?.toUpperCase()+' · '+(currentUser()?.sub||'').slice(0,8);

async function loadDashboard(){
  try{
    const [examsRes, resultsRes, analyticsRes] = await Promise.all([
      API.get('/api/exams'),
      API.get('/api/results/me'),
      API.get('/api/analytics/student/'+currentUser().sub),
    ]);

    const u = await API.get('/api/auth/me');
    document.getElementById('greeting').textContent = 'Hello, '+u.user.full_name+' 👋';
    document.getElementById('nav-name').textContent = u.user.role.toUpperCase()+' · '+u.user.full_name;

    const s = analyticsRes.summary || {};
    document.getElementById('stats').innerHTML = `
      <div class="stat-card"><div class="stat-label">Exams Available</div><div class="stat-value">${examsRes.data.length}</div></div>
      <div class="stat-card" style="border-left-color:var(--green)"><div class="stat-label">Taken</div><div class="stat-value">${resultsRes.data.length}</div></div>
      <div class="stat-card" style="border-left-color:var(--amber)"><div class="stat-label">Avg Score</div><div class="stat-value">${s.avg_percentage||0}%</div></div>
      <div class="stat-card" style="border-left-color:var(--green)"><div class="stat-label">Pass Rate</div><div class="stat-value">${s.pass_rate||0}%</div></div>
    `;

    renderExams(examsRes.data);
    renderResults(resultsRes.data);
  }catch(e){
    document.getElementById('flash').innerHTML=`<div class="flash flash-error">${e.message}</div>`;
  }
}

function renderExams(exams){
  const el=document.getElementById('exams-list');
  if(!exams.length){ el.innerHTML='<div class="card"><div class="empty"><div class="empty-icon">📋</div><div class="empty-title">No exams available</div></div></div>'; return; }
  el.innerHTML=exams.map(e=>`
    <div class="card" style="margin-bottom:12px;padding:20px;cursor:pointer;transition:all .15s" onmouseenter="this.style.borderColor='var(--blue)'" onmouseleave="this.style.borderColor=''" onclick="startExam('${e.id}')">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:8px">
        <strong style="font-size:15px">${e.title}</strong>
        <span class="badge badge-published">Available</span>
      </div>
      ${e.description?`<p style="font-size:13px;color:var(--slate-500);margin-bottom:10px">${e.description}</p>`:''}
      <div style="display:flex;gap:16px;font-size:13px;color:var(--slate-500);margin-bottom:12px">
        <span>⏱ ${e.duration_minutes} min</span>
        <span>📝 ${e.question_count} questions</span>
        <span>🏆 ${e.total_marks} marks</span>
        <span>✅ Pass: ${e.passing_marks}</span>
      </div>
      <button class="btn btn-primary btn-sm">Start Exam →</button>
    </div>
  `).join('');
}

function renderResults(results){
  const el=document.getElementById('results-list');
  if(!results.length){ el.innerHTML='<div class="card"><div class="empty"><div class="empty-icon">🏆</div><div class="empty-title">No results yet</div></div></div>'; return; }
  el.innerHTML=results.slice(0,5).map(r=>`
    <a href="/result?id=${r.id}" class="card" style="display:block;margin-bottom:10px;padding:16px 20px;text-decoration:none">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <strong style="font-size:14px;color:var(--slate-900)">${r.exam_title||'Exam'}</strong>
        <span class="badge ${r.is_passed?'badge-green':'badge-red'}">${r.is_passed?'PASSED':'FAILED'}</span>
      </div>
      <div style="font-size:13px;color:var(--slate-500);margin-bottom:8px">
        Score: <strong>${r.obtained_marks}/${r.total_marks}</strong> &nbsp;|&nbsp; Rank: <strong>#${r.rank||'—'}</strong>
      </div>
      <div class="progress"><div class="progress-bar ${r.is_passed?'green':'red'}" style="width:${r.percentage}%"></div></div>
      <div style="text-align:right;font-size:12px;font-weight:700;margin-top:3px;color:${r.is_passed?'var(--green)':'var(--red)'}">${r.percentage}%</div>
    </a>
  `).join('');
}

async function startExam(examId){
  try{
    const data = await API.post('/api/attempts/start',{exam_id:examId});
    localStorage.setItem('current_attempt',JSON.stringify(data));
    window.location='/exam';
  }catch(e){
    toast(e.message,'error');
  }
}

function logout(){ clearToken(); window.location='/login'; }
loadDashboard();
</script></body></html>"""

PAGE_EXAM = """<!DOCTYPE html>
<html><head><meta charset=UTF-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Exam — ExamPortal</title>""" + _COMMON_CSS + """
<style>
body{overflow:hidden;user-select:none;-webkit-user-select:none}
.exam-shell{display:grid;grid-template-rows:54px 1fr;grid-template-columns:1fr 250px;grid-template-areas:"top top" "main palette";height:100vh}
.exam-top{grid-area:top;background:#fff;border-bottom:1px solid var(--slate-200);display:flex;align-items:center;padding:0 20px;gap:16px;box-shadow:var(--shadow)}
.exam-title{font-weight:700;font-size:15px;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.timer{font-size:20px;font-weight:800;font-family:monospace;padding:6px 14px;border-radius:var(--radius);background:var(--slate-100);border:1px solid var(--slate-200);white-space:nowrap}
.timer.warn{background:var(--amber-light);border-color:var(--amber);color:var(--amber)}
.timer.danger{background:var(--red-light);border-color:var(--red);color:var(--red);animation:blink 1s infinite}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.5}}
.exam-main{grid-area:main;overflow-y:auto;padding:28px 36px;display:flex;flex-direction:column;gap:20px}
.q-card{background:#fff;border:1px solid var(--slate-200);border-radius:var(--radius-lg)}
.q-head{padding:14px 20px;background:var(--slate-50);border-bottom:1px solid var(--slate-200);display:flex;justify-content:space-between;align-items:center}
.q-num{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--slate-500)}
.q-marks{font-size:12px;font-weight:700;color:var(--blue);background:var(--blue-light);padding:2px 9px;border-radius:999px}
.q-body{padding:22px}
.q-text{font-size:16px;font-weight:500;line-height:1.7;margin-bottom:20px}
.opt{display:flex;align-items:flex-start;gap:12px;padding:13px 16px;border:2px solid var(--slate-200);border-radius:var(--radius);cursor:pointer;margin-bottom:9px;transition:all .15s}
.opt:hover{border-color:var(--blue);background:var(--blue-light)}
.opt.sel{border-color:var(--blue);background:var(--blue-light)}
.opt-ind{width:24px;height:24px;border-radius:50%;border:2px solid var(--slate-300);display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;flex-shrink:0;margin-top:1px;transition:all .15s}
.opt.sel .opt-ind{background:var(--blue);border-color:var(--blue);color:#fff}
.opt-text{font-size:15px;line-height:1.5}
.q-nav{display:flex;justify-content:space-between;align-items:center;padding:0 4px}
.exam-palette{grid-area:palette;background:#fff;border-left:1px solid var(--slate-200);overflow-y:auto;display:flex;flex-direction:column}
.pal-head{padding:14px 16px;font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--slate-500);border-bottom:1px solid var(--slate-200)}
.pal-legend{padding:10px 14px;border-bottom:1px solid var(--slate-200);display:flex;flex-direction:column;gap:5px}
.leg{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--slate-500)}
.dot{width:14px;height:14px;border-radius:3px;flex-shrink:0}
.pal-grid{padding:12px;display:grid;grid-template-columns:repeat(5,1fr);gap:5px;flex:1}
.pb{aspect-ratio:1;display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;border-radius:4px;border:1px solid var(--slate-200);background:var(--slate-100);color:var(--slate-500);cursor:pointer;transition:all .15s}
.pb:hover{transform:scale(1.1)}
.pb.cur{outline:2px solid var(--blue);outline-offset:1px}
.pb.answered{background:var(--green);color:#fff;border-color:var(--green)}
.pb.marked{background:var(--amber);color:#fff;border-color:var(--amber)}
.pb.visited{background:var(--red-light);color:var(--red);border-color:var(--red)}
.pal-foot{padding:12px;border-top:1px solid var(--slate-200)}
.viol-overlay{position:fixed;inset:0;background:rgba(0,0,0,.85);display:flex;align-items:center;justify-content:center;z-index:9999;backdrop-filter:blur(4px)}
.viol-box{background:#fff;border-radius:var(--radius-xl);padding:40px;max-width:420px;text-align:center;border:2px solid var(--red)}
</style></head>
<body>
<div class="exam-shell">
  <header class="exam-top">
    <div class="exam-title" id=exam-title>Loading exam…</div>
    <div style="flex:1;padding:0 16px"><div class="progress" style="height:5px"><div class="progress-bar green" id=prog style="width:0%"></div></div></div>
    <span style="font-size:13px;color:var(--slate-500)" id=q-counter>0/0</span>
    <div class="timer" id=timer>--:--</div>
    <button class="btn btn-danger btn-sm" onclick="confirmSubmit()">Submit</button>
  </header>

  <main class="exam-main" id=exam-main>
    <div style="text-align:center;padding:60px"><span class="spinner" style="width:36px;height:36px;border-width:3px"></span></div>
  </main>

  <aside class="exam-palette">
    <div class="pal-head">Question Palette</div>
    <div class="pal-legend">
      <div class="leg"><div class="dot" style="background:var(--green)"></div> Answered</div>
      <div class="leg"><div class="dot" style="background:var(--amber)"></div> Marked for review</div>
      <div class="leg"><div class="dot" style="background:var(--red-light);border:1px solid var(--red)"></div> Visited</div>
      <div class="leg"><div class="dot" style="background:var(--slate-200)"></div> Not visited</div>
    </div>
    <div class="pal-grid" id=palette></div>
    <div class="pal-foot">
      <div id=pal-summary style="font-size:12px;color:var(--slate-500);margin-bottom:10px;display:flex;flex-direction:column;gap:3px"></div>
      <button class="btn btn-success" style="width:100%" onclick="confirmSubmit()">✓ Submit Exam</button>
    </div>
  </aside>
</div>
""" + _COMMON_JS + """
<script>
const user = requireAuth();
let attemptData = JSON.parse(localStorage.getItem('current_attempt')||'null');
if(!attemptData){ toast('No active exam','error'); setTimeout(()=>window.location='/dashboard',1500); }

const ATTEMPT_ID = attemptData?.attempt_id;
const EXAM       = attemptData?.exam;
let questions    = [];
let responses    = {};   // qid -> [opt_id, ...]
let paletteState = {};   // qid -> {visited, marked, answered}
let currentIdx   = 0;
let timeLeft     = attemptData?.time_remaining_sec || (EXAM?.duration_minutes||30)*60;
let timerInterval, saveInterval;
let isSubmitting = false;

document.addEventListener('contextmenu', e=>{e.preventDefault(); logViolation('right_click','Right-click attempted');});
document.addEventListener('copy',  e=>{e.preventDefault();});
document.addEventListener('paste', e=>{e.preventDefault();});
document.addEventListener('cut',   e=>{e.preventDefault();});
document.addEventListener('visibilitychange', ()=>{ if(document.visibilityState==='hidden') logViolation('tab_switch','Switched tab or window'); });
window.addEventListener('blur', ()=>logViolation('focus_loss','Window lost focus'));

(async()=>{
  if(EXAM) document.getElementById('exam-title').textContent = EXAM.title;
  try{
    const res = await API.get('/api/exams/'+EXAM.id+'/questions');
    questions = res.data;
    document.getElementById('q-counter').textContent = '1/'+questions.length;
    startTimer();
    renderQuestion(currentIdx);
    saveInterval = setInterval(autoSave, 15000);
    if(EXAM) document.title = EXAM.title + ' — ExamPortal';
    // Enter fullscreen
    document.documentElement.requestFullscreen?.().catch(()=>{});
  }catch(e){ toast('Failed to load exam: '+e.message,'error'); }
})();

function startTimer(){
  const el=document.getElementById('timer');
  timerInterval = setInterval(()=>{
    if(timeLeft<=0){ clearInterval(timerInterval); doSubmit('timed_out'); return; }
    timeLeft--;
    const m=Math.floor(timeLeft/60), s=timeLeft%60;
    el.textContent=(m<10?'0':'')+m+':'+(s<10?'0':'')+s;
    el.className = 'timer'+(timeLeft<=60?' danger':timeLeft<=300?' warn':'');
  },1000);
}

function renderQuestion(idx){
  if(idx<0||idx>=questions.length) return;
  currentIdx=idx;
  const q=questions[idx];
  paletteState[q.id]=paletteState[q.id]||{};
  paletteState[q.id].visited=true;
  const sel=responses[q.id]||[];
  document.getElementById('q-counter').textContent=(idx+1)+'/'+questions.length;
  const letters='ABCD';
  document.getElementById('exam-main').innerHTML=`
    <div class="q-card">
      <div class="q-head">
        <span class="q-num">Question ${idx+1} of ${questions.length}</span>
        <span class="q-marks">${q.exam_marks||q.marks||1} mark(s)</span>
      </div>
      <div class="q-body">
        <div class="q-text">${escHtml(q.text)}</div>
        <div id=opts>
          ${q.options.map((o,i)=>`
            <div class="opt${sel.includes(o.id)?' sel':''}" onclick="selectOpt('${q.id}','${o.id}')" data-oid="${o.id}">
              <div class="opt-ind">${letters[i]||i+1}</div>
              <div class="opt-text">${escHtml(o.option_text)}</div>
            </div>`).join('')}
        </div>
      </div>
    </div>
    <div class="q-nav">
      <button class="btn btn-secondary" onclick="go(${idx-1})" ${idx===0?'disabled':''}>← Prev</button>
      <div style="display:flex;gap:8px">
        <button class="btn btn-sm" style="border:1px solid var(--amber);color:var(--amber);background:${paletteState[q.id]?.marked?'var(--amber-light)':'transparent'}" onclick="toggleMark('${q.id}')" id=mark-btn>
          🚩 ${paletteState[q.id]?.marked?'Marked':'Mark for Review'}
        </button>
        <button class="btn btn-ghost btn-sm" onclick="clearResp('${q.id}')">Clear</button>
      </div>
      ${idx<questions.length-1
        ?`<button class="btn btn-primary" onclick="go(${idx+1})">Next →</button>`
        :`<button class="btn btn-success" onclick="confirmSubmit()">Submit ✓</button>`}
    </div>
  `;
  updatePalette();
  updateProgress();
}

function selectOpt(qid, oid){
  responses[qid]=responses[qid]||[];
  const already=responses[qid].includes(oid);
  // Single-select for now
  responses[qid]=already?[]:[oid];
  paletteState[qid]=paletteState[qid]||{};
  paletteState[qid].answered=responses[qid].length>0;
  document.querySelectorAll('.opt').forEach(el=>{
    el.classList.toggle('sel', responses[qid].includes(el.dataset.oid));
  });
  updatePalette();
  updateProgress();
  scheduleSave(qid);
}

function clearResp(qid){
  delete responses[qid];
  if(paletteState[qid]) paletteState[qid].answered=false;
  document.querySelectorAll('.opt').forEach(el=>el.classList.remove('sel'));
  updatePalette(); updateProgress();
}

function toggleMark(qid){
  paletteState[qid]=paletteState[qid]||{};
  const m=!paletteState[qid].marked;
  paletteState[qid].marked=m;
  document.getElementById('mark-btn').innerHTML='🚩 '+(m?'Marked':'Mark for Review');
  document.getElementById('mark-btn').style.background=m?'var(--amber-light)':'transparent';
  API.post('/api/attempts/review',{attempt_id:ATTEMPT_ID,question_id:qid,marked:m}).catch(()=>{});
  updatePalette();
}

let saveTimer=null;
function scheduleSave(qid){ clearTimeout(saveTimer); saveTimer=setTimeout(()=>saveResp(qid),800); }

async function saveResp(qid){
  try{
    const r=await API.post('/api/attempts/save',{
      attempt_id:ATTEMPT_ID, question_id:qid,
      selected_option_ids:responses[qid]||[],
      time_remaining_sec:timeLeft, current_question_idx:currentIdx
    });
    if(r.auto_submitted){
      clearInterval(timerInterval); clearInterval(saveInterval);
      toast('Time expired — exam submitted!','info',5000);
      localStorage.removeItem('current_attempt');
      setTimeout(()=>window.location='/dashboard',2000);
    }
  }catch(e){ console.warn('save failed',e); }
}

async function autoSave(){
  if(questions.length===0) return;
  const q=questions[currentIdx];
  if(q) saveResp(q.id);
}

function go(idx){
  if(idx<0||idx>=questions.length) return;
  autoSave();
  renderQuestion(idx);
}

function updatePalette(){
  const grid=document.getElementById('palette');
  if(!grid) return;
  grid.innerHTML=questions.map((q,i)=>{
    const s=paletteState[q.id]||{};
    let cls='';
    if(s.answered&&s.marked) cls='marked';
    else if(s.answered) cls='answered';
    else if(s.marked)   cls='marked';
    else if(s.visited)  cls='visited';
    return `<button class="pb ${cls} ${i===currentIdx?'cur':''}" onclick="go(${i})" title="Q${i+1}">${i+1}</button>`;
  }).join('');

  const answered=Object.values(paletteState).filter(s=>s.answered).length;
  const marked=Object.values(paletteState).filter(s=>s.marked).length;
  const sumEl=document.getElementById('pal-summary');
  if(sumEl) sumEl.innerHTML=`
    <span style="color:var(--green)">✓ ${answered} answered</span>
    <span style="color:var(--amber)">🚩 ${marked} marked</span>
    <span>${questions.length-answered} remaining</span>
  `;
}

function updateProgress(){
  const answered=Object.values(paletteState).filter(s=>s.answered).length;
  const pct=questions.length?Math.round(answered/questions.length*100):0;
  const b=document.getElementById('prog');
  if(b) b.style.width=pct+'%';
}

function confirmSubmit(){
  const answered=Object.values(paletteState).filter(s=>s.answered).length;
  const unanswered=questions.length-answered;
  const msg=unanswered>0?`You have ${unanswered} unanswered question(s). Submit anyway?`:'Submit your exam? This cannot be undone.';
  if(!confirm(msg)) return;
  doSubmit('submitted');
}

async function doSubmit(reason){
  if(isSubmitting) return;
  isSubmitting=true;
  clearInterval(timerInterval); clearInterval(saveInterval);
  toast('Submitting exam…','info',8000);
  try{
    const r=await API.post('/api/attempts/submit',{attempt_id:ATTEMPT_ID});
    localStorage.removeItem('current_attempt');
    window.location='/result?id='+r.result_id;
  }catch(e){
    toast('Submit failed: '+e.message,'error');
    isSubmitting=false;
  }
}

async function logViolation(type, desc){
  try{
    const r=await API.post('/api/proctoring/violation',{attempt_id:ATTEMPT_ID,violation_type:type,description:desc});
    if(r.auto_submitted){
      showViolationModal(true);
      setTimeout(()=>{window.location='/dashboard';},3000);
      return;
    }
    showViolationModal(false, r.violation_count, r.warnings_remaining);
  }catch(e){}
}

function showViolationModal(autoSub, count=0, remaining=0){
  const existing=document.getElementById('viol-overlay');
  if(existing) existing.remove();
  const d=document.createElement('div');
  d.id='viol-overlay'; d.className='viol-overlay';
  d.innerHTML=autoSub?`
    <div class="viol-box">
      <div style="font-size:48px;margin-bottom:12px">🚫</div>
      <div style="font-size:20px;font-weight:700;color:var(--red);margin-bottom:10px">Exam Auto-Submitted</div>
      <p style="color:var(--slate-500);margin-bottom:16px">Too many integrity violations. Redirecting…</p>
      <div class="spinner" style="margin:0 auto"></div>
    </div>`:`
    <div class="viol-box">
      <div style="font-size:48px;margin-bottom:12px">⚠️</div>
      <div style="font-size:20px;font-weight:700;color:var(--amber);margin-bottom:10px">Integrity Warning</div>
      <p style="color:var(--slate-500);margin-bottom:8px">Please stay on this exam window and do not switch tabs.</p>
      <p style="font-size:14px;font-weight:600;color:var(--slate-700);margin-bottom:20px">Warning ${count} of 3 — ${remaining} remaining before auto-submit</p>
      <button class="btn btn-primary" onclick="document.getElementById('viol-overlay').remove();document.documentElement.requestFullscreen?.()">Resume Exam</button>
    </div>`;
  document.body.appendChild(d);
}

document.addEventListener('fullscreenchange',()=>{
  if(!document.fullscreenElement) logViolation('fullscreen_exit','Exited fullscreen');
});
document.addEventListener('keydown',e=>{
  if(e.key==='ArrowRight'||e.key==='n') go(currentIdx+1);
  else if(e.key==='ArrowLeft'||e.key==='p') go(currentIdx-1);
  else if(e.key>='1'&&e.key<='9') go(parseInt(e.key)-1);
});

function escHtml(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
</script></body></html>"""

PAGE_RESULT = """<!DOCTYPE html>
<html><head><meta charset=UTF-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Result — ExamPortal</title>""" + _COMMON_CSS + """</head><body>
<nav class="nav">
  <span class="nav-brand">Exam<span>Portal</span></span>
  <div class="nav-right">
    <button class="btn btn-ghost btn-sm" onclick="window.location='/dashboard'">← Dashboard</button>
    <button class="btn btn-ghost btn-sm" onclick="clearToken();window.location='/login'">Logout</button>
  </div>
</nav>
<main class="main" style="max-width:820px">
  <div id=content>
    <div style="text-align:center;padding:60px"><span class="spinner" style="width:36px;height:36px;border-width:3px"></span></div>
  </div>
</main>
""" + _COMMON_JS + """
<script>
requireAuth();
const params=new URLSearchParams(location.search);
const rid=params.get('id');
if(!rid){ document.getElementById('content').innerHTML='<p>No result ID provided.</p>'; }
else loadResult(rid);

async function loadResult(rid){
  try{
    const data=await API.get('/api/results/'+rid);
    const r=data.result, details=data.details||[];
    const passed=r.is_passed;
    document.title=(passed?'Passed':'Failed')+' — '+r.exam_title;
    document.getElementById('content').innerHTML=`
      <div style="margin-bottom:24px">
        <a href="/dashboard" class="btn btn-secondary btn-sm">← Dashboard</a>
      </div>

      <div class="card" style="margin-bottom:24px;overflow:hidden">
        <div style="padding:36px;text-align:center;background:${passed?'linear-gradient(135deg,#f0fdf4,#dcfce7)':'linear-gradient(135deg,#fef2f2,#fee2e2)'};border-bottom:1px solid var(--slate-200)">
          <div style="font-size:56px;margin-bottom:8px">${passed?'🎉':'😔'}</div>
          <h1 style="font-size:26px;font-weight:800;color:${passed?'var(--green)':'var(--red)'}">${passed?'Congratulations! You Passed':'Better luck next time'}</h1>
          <div style="font-size:52px;font-weight:800;margin:14px 0;color:var(--slate-900)">${r.percentage}%</div>
          <div style="font-size:16px;color:var(--slate-500)">${r.obtained_marks} / ${r.total_marks} marks</div>
          ${r.rank?`<div style="margin-top:10px"><span class="badge badge-blue" style="font-size:13px;padding:6px 16px">🏆 Rank #${r.rank}</span></div>`:''}
        </div>
        <div style="display:grid;grid-template-columns:repeat(4,1fr)">
          ${[
            ['✓ Correct',r.correct_count,'var(--green)'],
            ['✗ Wrong',r.wrong_count,'var(--red)'],
            ['— Skipped',r.skipped_count,'var(--slate-400)'],
            ['📅 Date',r.evaluated_at?.slice(0,10)||'—','var(--slate-500)'],
          ].map(([lbl,val,color],i)=>`
            <div style="padding:18px;text-align:center${i<3?';border-right:1px solid var(--slate-200)':''}">
              <div style="font-size:22px;font-weight:800;color:${color}">${val}</div>
              <div style="font-size:12px;color:var(--slate-500);margin-top:3px">${lbl}</div>
            </div>`).join('')}
        </div>
      </div>

      ${details.length?`
      <div class="card">
        <div class="card-header"><h2 class="card-title">Answer Review</h2></div>
        ${details.map((d,i)=>{
          const correct=d.is_correct;
          const skipped=!JSON.parse(d.selected_option_ids||'[]').length;
          return `
          <div style="padding:16px 22px;border-bottom:1px solid var(--slate-100);display:flex;align-items:flex-start;gap:14px;${i===details.length-1?'border-bottom:none':''}">
            <div style="width:30px;height:30px;border-radius:50%;flex-shrink:0;display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:700;
              ${correct?'background:var(--green-light);color:var(--green);border:2px solid var(--green)':
                skipped?'background:var(--slate-100);color:var(--slate-400);border:2px solid var(--slate-300)':
                'background:var(--red-light);color:var(--red);border:2px solid var(--red)'}">
              ${correct?'✓':skipped?'—':'✗'}
            </div>
            <div style="flex:1">
              <div style="font-size:14px;font-weight:500;margin-bottom:2px">Q${i+1}: ${escHtml(d.question_text||'')}</div>
              <div style="font-size:13px;color:${correct?'var(--green)':skipped?'var(--slate-400)':'var(--red)'}">
                ${correct?'Correct':skipped?'Skipped':'Incorrect'}
              </div>
            </div>
            <div style="font-size:14px;font-weight:800;color:${d.marks_awarded>0?'var(--green)':d.marks_awarded<0?'var(--red)':'var(--slate-400)'}">
              ${d.marks_awarded>0?'+':''}${d.marks_awarded}
            </div>
          </div>`;
        }).join('')}
      </div>`:''}

      <div style="display:flex;gap:10px;justify-content:center;margin-top:24px">
        <a href="/dashboard" class="btn btn-primary">← Back to Dashboard</a>
      </div>
    `;
  }catch(e){
    document.getElementById('content').innerHTML=`<div class="flash flash-error">${e.message}</div>`;
  }
}
function escHtml(s){ return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
</script></body></html>"""

PAGE_ADMIN = """<!DOCTYPE html>
<html><head><meta charset=UTF-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Admin — ExamPortal</title>""" + _COMMON_CSS + """
<style>
.sidebar{position:fixed;top:56px;left:0;bottom:0;width:210px;background:#fff;border-right:1px solid var(--slate-200);padding:16px 12px;overflow-y:auto;z-index:50}
.sb-item{display:flex;align-items:center;gap:8px;padding:9px 12px;border-radius:var(--radius);font-size:14px;font-weight:500;color:var(--slate-600);cursor:pointer;margin-bottom:4px;border:none;background:none;width:100%;text-align:left}
.sb-item:hover,.sb-item.active{background:var(--blue-light);color:var(--blue)}
.admin-main{margin-top:56px;margin-left:210px;padding:28px 28px;max-width:1100px}
.section{display:none}.section.active{display:block}
.form-row{display:grid;grid-template-columns:1fr 1fr;gap:16px}
</style></head><body>
<nav class="nav">
  <span class="nav-brand">Exam<span>Portal</span> <span style="font-size:12px;background:var(--blue-light);color:var(--blue);padding:2px 8px;border-radius:999px">ADMIN</span></span>
  <div class="nav-right">
    <span class="nav-user" id=nav-name></span>
    <button class="btn btn-ghost btn-sm" onclick="clearToken();window.location='/login'">Logout</button>
  </div>
</nav>

<nav class="sidebar">
  <button class="sb-item active" onclick="show('overview')" id=sb-overview>📊 Overview</button>
  <button class="sb-item" onclick="show('questions')" id=sb-questions>❓ Questions</button>
  <button class="sb-item" onclick="show('exams')" id=sb-exams>📋 Exams</button>
  <button class="sb-item" onclick="show('users')" id=sb-users>👥 Users</button>
</nav>

<main class="admin-main">
  <div id=flash></div>

  <!-- Overview -->
  <div class="section active" id=sec-overview>
    <div class="page-header"><div><h1 class="page-title">Dashboard</h1><p class="page-sub">Platform overview</p></div></div>
    <div class="stats-grid" id=overview-stats></div>
    <div class="card">
      <div class="card-header"><h2 class="card-title">Recent Attempts</h2></div>
      <div id=recent-attempts></div>
    </div>
  </div>

  <!-- Questions -->
  <div class="section" id=sec-questions>
    <div class="page-header">
      <div><h1 class="page-title">Question Bank</h1><p class="page-sub" id=q-count></p></div>
      <button class="btn btn-primary" onclick="showQForm()">+ New Question</button>
    </div>
    <div style="display:flex;gap:10px;margin-bottom:20px">
      <input class="form-control" id=q-search placeholder="Search…" style="flex:1" oninput="filterQuestions()" />
      <select class="form-control" id=q-diff style="width:160px" onchange="filterQuestions()">
        <option value="">All Difficulties</option>
        <option>easy</option><option>medium</option><option>hard</option>
      </select>
    </div>
    <div id=q-list></div>
  </div>

  <!-- Exams -->
  <div class="section" id=sec-exams>
    <div class="page-header">
      <div><h1 class="page-title">Exams</h1><p class="page-sub" id=e-count></p></div>
      <button class="btn btn-primary" onclick="showExamForm()">+ New Exam</button>
    </div>
    <div id=exam-list></div>
  </div>

  <!-- Users -->
  <div class="section" id=sec-users>
    <div class="page-header"><div><h1 class="page-title">Users</h1></div>
    <div style="display:flex;gap:6px">
      <button class="btn btn-secondary btn-sm" onclick="loadUsers()">All</button>
      <button class="btn btn-secondary btn-sm" onclick="loadUsers('student')">Students</button>
      <button class="btn btn-secondary btn-sm" onclick="loadUsers('teacher')">Teachers</button>
    </div></div>
    <div id=user-list></div>
  </div>
</main>

<!-- Question Modal -->
<div id=q-modal style="display:none" class="modal-overlay">
  <div class="modal" style="max-width:640px;width:100%;max-height:90vh;overflow-y:auto">
    <h2 class="modal-title" id=q-modal-title>New Question</h2>
    <div class="form-group">
      <label class="form-label">Question Text *</label>
      <textarea class="form-control" id=qf-text rows=3 placeholder="Enter question…"></textarea>
    </div>
    <div class="form-row">
      <div class="form-group"><label class="form-label">Difficulty</label>
        <select class="form-control" id=qf-diff>
          <option>easy</option><option selected>medium</option><option>hard</option>
        </select></div>
      <div class="form-group"><label class="form-label">Marks</label>
        <input class="form-control" type=number id=qf-marks value=1 min=0.5 step=0.5 /></div>
    </div>
    <div class="form-group">
      <label class="form-label">Explanation (optional)</label>
      <input class="form-control" id=qf-expl placeholder="Explain the correct answer…" />
    </div>
    <div class="form-group">
      <label class="form-label" style="margin-bottom:10px">Options (check correct answer)</label>
      <div id=qf-opts></div>
      <button type=button class="btn btn-ghost btn-sm" onclick="addOption()" style="margin-top:8px">+ Add Option</button>
    </div>
    <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:8px">
      <button class="btn btn-secondary" onclick="closeQModal()">Cancel</button>
      <button class="btn btn-primary" onclick="saveQuestion()" id=qf-save-btn>Create Question</button>
    </div>
  </div>
</div>

<!-- Exam Modal -->
<div id=e-modal style="display:none" class="modal-overlay">
  <div class="modal" style="max-width:580px;width:100%;max-height:90vh;overflow-y:auto">
    <h2 class="modal-title">New Exam</h2>
    <div class="form-group"><label class="form-label">Title *</label>
      <input class="form-control" id=ef-title placeholder="Exam title…" /></div>
    <div class="form-group"><label class="form-label">Description</label>
      <textarea class="form-control" id=ef-desc rows=2 placeholder="Optional description…"></textarea></div>
    <div class="form-group"><label class="form-label">Instructions</label>
      <textarea class="form-control" id=ef-instr rows=2 placeholder="Read carefully before starting…"></textarea></div>
    <div class="form-row">
      <div class="form-group"><label class="form-label">Duration (min)</label>
        <input class="form-control" type=number id=ef-dur value=60 min=1 /></div>
      <div class="form-group"><label class="form-label">Passing Marks</label>
        <input class="form-control" type=number id=ef-pass value=0 min=0 step=0.5 /></div>
    </div>
    <div class="form-row">
      <div class="form-group"><label class="form-label">Max Attempts</label>
        <input class="form-control" type=number id=ef-att value=1 min=1 /></div>
    </div>
    <div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px">
      <label style="display:flex;align-items:center;gap:6px;font-size:14px;cursor:pointer">
        <input type=checkbox id=ef-rand checked /> Randomize Questions</label>
      <label style="display:flex;align-items:center;gap:6px;font-size:14px;cursor:pointer">
        <input type=checkbox id=ef-neg /> Negative Marking</label>
    </div>
    <div style="display:flex;gap:10px;justify-content:flex-end">
      <button class="btn btn-secondary" onclick="closeEModal()">Cancel</button>
      <button class="btn btn-primary" onclick="saveExam()">Create Exam</button>
    </div>
  </div>
</div>

<!-- Exam Detail Modal -->
<div id=ed-modal style="display:none" class="modal-overlay">
  <div class="modal" style="max-width:720px;width:100%;max-height:90vh;overflow-y:auto">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 class="modal-title" id=ed-title style="margin-bottom:0">Exam Detail</h2>
      <button class="btn btn-ghost btn-sm" onclick="document.getElementById('ed-modal').style.display='none'">✕</button>
    </div>
    <div id=ed-content></div>
  </div>
</div>

""" + _COMMON_JS + """
<script>
const user = requireAuth();
if(user && user.role==='student') window.location='/dashboard';

let allQuestions=[], allExams=[], editingQId=null;

(async()=>{
  const u = await API.get('/api/auth/me').catch(()=>null);
  if(u) document.getElementById('nav-name').textContent = u.user.role.toUpperCase()+' · '+u.user.full_name;
  loadOverview();
  loadQuestions();
  loadExams();
})();

function show(sec){
  document.querySelectorAll('.section').forEach(s=>s.classList.remove('active'));
  document.querySelectorAll('.sb-item').forEach(s=>s.classList.remove('active'));
  document.getElementById('sec-'+sec).classList.add('active');
  document.getElementById('sb-'+sec).classList.add('active');
  if(sec==='users') loadUsers();
}

// ── Overview ──────────────────────────────────────────────
async function loadOverview(){
  try{
    const d=await API.get('/api/analytics/overview');
    const t=d.totals;
    document.getElementById('overview-stats').innerHTML=`
      <div class="stat-card"><div class="stat-label">Users</div><div class="stat-value">${t.users}</div></div>
      <div class="stat-card" style="border-left-color:var(--purple,#a855f7)"><div class="stat-label">Exams</div><div class="stat-value">${t.exams}</div></div>
      <div class="stat-card" style="border-left-color:var(--green)"><div class="stat-label">Questions</div><div class="stat-value">${t.questions}</div></div>
      <div class="stat-card" style="border-left-color:var(--amber)"><div class="stat-label">Attempts</div><div class="stat-value">${t.attempts}</div></div>
      <div class="stat-card" style="border-left-color:var(--red)"><div class="stat-label">Results</div><div class="stat-value">${t.results}</div></div>
    `;
    const ra=d.recent_attempts||[];
    document.getElementById('recent-attempts').innerHTML=ra.length?`
      <table><thead><tr><th>Student</th><th>Exam</th><th>Status</th><th>Started</th></tr></thead><tbody>
      ${ra.map(a=>`<tr>
        <td><strong>${esc(a.full_name)}</strong></td>
        <td>${esc(a.title)}</td>
        <td><span class="badge ${a.status==='submitted'?'badge-green':a.status==='in_progress'?'badge-blue':'badge-amber'}">${a.status}</span></td>
        <td style="color:var(--slate-500);font-size:13px">${(a.started_at||'').slice(0,16)}</td>
      </tr>`).join('')}
      </tbody></table>`:'<div class="empty"><div class="empty-icon">📊</div><div class="empty-title">No attempts yet</div></div>';
  }catch(e){ toast(e.message,'error'); }
}

// ── Questions ─────────────────────────────────────────────
async function loadQuestions(){
  try{
    const d=await API.get('/api/questions');
    allQuestions=d.data||[];
    document.getElementById('q-count').textContent=allQuestions.length+' questions';
    renderQuestions(allQuestions);
  }catch(e){ toast(e.message,'error'); }
}

function filterQuestions(){
  const search=document.getElementById('q-search').value.toLowerCase();
  const diff=document.getElementById('q-diff').value;
  renderQuestions(allQuestions.filter(q=>
    (!search||q.text.toLowerCase().includes(search))&&
    (!diff||q.difficulty===diff)
  ));
}

function renderQuestions(qs){
  const el=document.getElementById('q-list');
  if(!qs.length){ el.innerHTML='<div class="card"><div class="empty"><div class="empty-icon">❓</div><div class="empty-title">No questions found</div></div></div>'; return; }
  el.innerHTML='<div class="table-wrap"><table><thead><tr><th style="width:55%">Question</th><th>Difficulty</th><th>Marks</th><th>Options</th><th>Actions</th></tr></thead><tbody>'+
  qs.map(q=>`<tr>
    <td style="font-size:14px;font-weight:500;max-width:400px">${esc(q.text.slice(0,100))}${q.text.length>100?'…':''}</td>
    <td><span class="badge badge-${q.difficulty}">${q.difficulty}</span></td>
    <td><strong>${q.marks}</strong></td>
    <td style="color:var(--slate-500);font-size:13px">${(q.options||[]).length} options</td>
    <td><div style="display:flex;gap:6px">
      <button class="btn btn-secondary btn-sm" onclick="editQ('${q.id}')">Edit</button>
      <button class="btn btn-ghost btn-sm" style="color:var(--red)" onclick="delQ('${q.id}')">Del</button>
    </div></td>
  </tr>`).join('')+
  '</tbody></table></div>';
}

function showQForm(qid=null){
  editingQId=qid;
  document.getElementById('q-modal-title').textContent=qid?'Edit Question':'New Question';
  document.getElementById('qf-save-btn').textContent=qid?'Update Question':'Create Question';
  if(!qid){
    document.getElementById('qf-text').value='';
    document.getElementById('qf-diff').value='medium';
    document.getElementById('qf-marks').value=1;
    document.getElementById('qf-expl').value='';
    setDefaultOptions();
  }
  document.getElementById('q-modal').style.display='flex';
  document.getElementById('qf-text').focus();
}

function editQ(qid){
  const q=allQuestions.find(x=>x.id===qid);
  if(!q) return;
  editingQId=qid;
  document.getElementById('q-modal-title').textContent='Edit Question';
  document.getElementById('qf-save-btn').textContent='Update Question';
  document.getElementById('qf-text').value=q.text;
  document.getElementById('qf-diff').value=q.difficulty;
  document.getElementById('qf-marks').value=q.marks;
  document.getElementById('qf-expl').value=q.explanation||'';
  const container=document.getElementById('qf-opts');
  container.innerHTML='';
  (q.options||[]).forEach(o=>addOptionRow(o.option_text, o.is_correct));
  document.getElementById('q-modal').style.display='flex';
}

function setDefaultOptions(){
  const c=document.getElementById('qf-opts'); c.innerHTML='';
  for(let i=0;i<4;i++) addOptionRow('',false);
}

function addOption(){ addOptionRow('',false); }

function addOptionRow(text='', correct=false){
  const c=document.getElementById('qf-opts');
  const d=document.createElement('div');
  d.style.cssText='display:flex;align-items:center;gap:8px;margin-bottom:8px';
  d.innerHTML=`
    <input type=checkbox class=opt-correct ${correct?'checked':''} style="width:16px;height:16px;accent-color:var(--blue);cursor:pointer" title="Correct answer" />
    <input type=text class="form-control opt-text" value="${esc(text)}" placeholder="Option text…" style="flex:1" />
    <button type=button class="btn btn-ghost btn-sm" style="color:var(--red);flex-shrink:0" onclick="this.parentElement.remove()">✕</button>`;
  c.appendChild(d);
}

function closeQModal(){ document.getElementById('q-modal').style.display='none'; editingQId=null; }

async function saveQuestion(){
  const text=document.getElementById('qf-text').value.trim();
  const difficulty=document.getElementById('qf-diff').value;
  const marks=parseFloat(document.getElementById('qf-marks').value)||1;
  const explanation=document.getElementById('qf-expl').value.trim()||null;
  const opts=[...document.querySelectorAll('#qf-opts>div')].map(d=>({
    option_text:d.querySelector('.opt-text').value.trim(),
    is_correct:d.querySelector('.opt-correct').checked
  })).filter(o=>o.option_text);
  if(!text){ toast('Question text required','error'); return; }
  if(opts.length<2){ toast('At least 2 options required','error'); return; }
  if(!opts.some(o=>o.is_correct)){ toast('Mark at least one correct answer','error'); return; }
  const btn=document.getElementById('qf-save-btn');
  btn.disabled=true; btn.innerHTML='<span class="spinner"></span> Saving…';
  try{
    if(editingQId){
      await API.del('/api/questions/'+editingQId);
    }
    await API.post('/api/questions',{text,difficulty,marks,explanation,options:opts});
    closeQModal();
    await loadQuestions();
    toast(editingQId?'Question updated':'Question created','success');
  }catch(e){ toast(e.message,'error'); }
  finally{ btn.disabled=false; btn.textContent=editingQId?'Update Question':'Create Question'; }
}

async function delQ(qid){
  if(!confirm('Deactivate this question?')) return;
  try{ await API.del('/api/questions/'+qid); await loadQuestions(); toast('Deleted','success'); }
  catch(e){ toast(e.message,'error'); }
}

// ── Exams ──────────────────────────────────────────────────
async function loadExams(){
  try{
    const d=await API.get('/api/exams');
    allExams=d.data||[];
    document.getElementById('e-count').textContent=allExams.length+' exams';
    renderExams(allExams);
  }catch(e){}
}

function renderExams(exams){
  const el=document.getElementById('exam-list');
  if(!exams.length){ el.innerHTML='<div class="card"><div class="empty"><div class="empty-icon">📋</div><div class="empty-title">No exams yet</div></div></div>'; return; }
  el.innerHTML=exams.map(e=>`
    <div class="card" style="margin-bottom:12px;padding:20px">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:8px">
        <div>
          <strong style="font-size:16px">${esc(e.title)}</strong>
          <span class="badge badge-${e.status}" style="margin-left:10px">${e.status}</span>
        </div>
        <div style="display:flex;gap:8px">
          <button class="btn btn-secondary btn-sm" onclick="viewExam('${e.id}')">View →</button>
          ${e.status==='draft'?`<button class="btn btn-success btn-sm" onclick="publishExam('${e.id}')">Publish</button>`:''}
        </div>
      </div>
      <div style="display:flex;gap:20px;font-size:13px;color:var(--slate-500)">
        <span>⏱ ${e.duration_minutes} min</span>
        <span>📝 ${e.question_count} questions</span>
        <span>🏆 ${e.total_marks} marks</span>
        <span>✅ Pass: ${e.passing_marks}</span>
      </div>
    </div>`).join('');
}

function showExamForm(){ document.getElementById('e-modal').style.display='flex'; }
function closeEModal(){ document.getElementById('e-modal').style.display='none'; }

async function saveExam(){
  const title=document.getElementById('ef-title').value.trim();
  if(!title){ toast('Title required','error'); return; }
  try{
    await API.post('/api/exams',{
      title, description:document.getElementById('ef-desc').value.trim()||null,
      instructions:document.getElementById('ef-instr').value.trim()||null,
      duration_minutes:parseInt(document.getElementById('ef-dur').value)||60,
      passing_marks:parseFloat(document.getElementById('ef-pass').value)||0,
      max_attempts:parseInt(document.getElementById('ef-att').value)||1,
      randomize_questions:document.getElementById('ef-rand').checked,
      negative_marking:document.getElementById('ef-neg').checked,
    });
    closeEModal();
    await loadExams();
    toast('Exam created!','success');
  }catch(e){ toast(e.message,'error'); }
}

async function publishExam(eid){
  try{
    await API.patch('/api/exams/'+eid,{status:'published'});
    await loadExams();
    toast('Exam published!','success');
  }catch(e){ toast(e.message,'error'); }
}

async function viewExam(eid){
  const exam=allExams.find(e=>e.id===eid);
  document.getElementById('ed-title').textContent=exam?.title||'Exam';
  document.getElementById('ed-modal').style.display='flex';
  document.getElementById('ed-content').innerHTML='<div style="text-align:center;padding:30px"><span class="spinner"></span></div>';

  try{
    const [qRes, rRes] = await Promise.all([
      API.get('/api/exams/'+eid+'/questions'),
      API.get('/api/results/exam/'+eid),
    ]);
    const qs=qRes.data||[], rs=rRes.data||[];
    document.getElementById('ed-content').innerHTML=`
      <div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px">
        <div class="stat-card" style="flex:1;padding:14px"><div class="stat-label">Questions</div><div class="stat-value" style="font-size:22px">${qs.length}</div></div>
        <div class="stat-card" style="flex:1;padding:14px"><div class="stat-label">Attempts</div><div class="stat-value" style="font-size:22px">${rs.length}</div></div>
        <div class="stat-card" style="flex:1;padding:14px;border-left-color:var(--green)"><div class="stat-label">Pass Rate</div><div class="stat-value" style="font-size:22px">${rs.length?Math.round(rs.filter(r=>r.is_passed).length/rs.length*100):0}%</div></div>
      </div>
      <h3 style="font-size:15px;font-weight:700;margin-bottom:10px">Add Questions from Bank</h3>
      <div id=add-qs-list style="max-height:200px;overflow-y:auto;border:1px solid var(--slate-200);border-radius:var(--radius);margin-bottom:16px">
        ${allQuestions.map(q=>`
          <label style="display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--slate-100);cursor:pointer">
            <input type=checkbox value="${q.id}" ${qs.find(x=>x.id===q.id)?'checked disabled':''} />
            <span style="font-size:13px;flex:1">${esc(q.text.slice(0,80))}</span>
            <span class="badge badge-${q.difficulty}">${q.difficulty}</span>
            <span style="font-size:12px;color:var(--slate-400)">${q.marks}m</span>
          </label>`).join('')}
      </div>
      <button class="btn btn-primary btn-sm" onclick="addQsToExam('${eid}')">+ Add Selected</button>
      ${rs.length?`
      <h3 style="font-size:15px;font-weight:700;margin:20px 0 10px">Results</h3>
      <div class="table-wrap"><table><thead><tr><th>Student</th><th>Score</th><th>%</th><th>Rank</th><th>Status</th></tr></thead><tbody>
        ${rs.map(r=>`<tr>
          <td><strong>${esc(r.student_name)}</strong></td>
          <td>${r.obtained_marks}/${r.total_marks}</td>
          <td style="font-weight:700;color:${r.is_passed?'var(--green)':'var(--red)'}">${r.percentage}%</td>
          <td>#${r.rank||'—'}</td>
          <td><span class="badge ${r.is_passed?'badge-green':'badge-red'}">${r.is_passed?'PASS':'FAIL'}</span></td>
        </tr>`).join('')}
      </tbody></table></div>`:'<p style="color:var(--slate-400);font-size:14px;margin-top:16px">No results yet.</p>'}
    `;
  }catch(e){ document.getElementById('ed-content').innerHTML=`<p style="color:var(--red)">${e.message}</p>`; }
}

async function addQsToExam(eid){
  const checked=[...document.querySelectorAll('#add-qs-list input:checked:not(:disabled)')].map(x=>x.value);
  if(!checked.length){ toast('No questions selected','error'); return; }
  try{
    await API.post('/api/exams/'+eid+'/questions',{question_ids:checked});
    await loadExams();
    toast(checked.length+' question(s) added','success');
    viewExam(eid);
  }catch(e){ toast(e.message,'error'); }
}

// ── Users ──────────────────────────────────────────────────
async function loadUsers(role=''){
  try{
    const d=await API.get('/api/users', role?{role}:{});
    const users=d.data||[];
    document.getElementById('user-list').innerHTML=users.length?`
      <div class="table-wrap"><table><thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Status</th><th>Joined</th></tr></thead><tbody>
        ${users.map(u=>`<tr>
          <td><strong>${esc(u.full_name)}</strong></td>
          <td style="color:var(--slate-500)">${esc(u.email)}</td>
          <td><span class="badge ${u.role==='admin'?'badge-amber':u.role==='teacher'?'badge-blue':'badge-green'}">${u.role}</span></td>
          <td><span class="badge ${u.is_active?'badge-green':'badge-slate'}">${u.is_active?'Active':'Inactive'}</span></td>
          <td style="font-size:13px;color:var(--slate-500)">${(u.created_at||'').slice(0,10)}</td>
        </tr>`).join('')}
      </tbody></table></div>`:'<div class="card"><div class="empty"><div class="empty-icon">👥</div><div class="empty-title">No users found</div></div></div>';
  }catch(e){ toast(e.message,'error'); }
}

function esc(s){ return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
</script></body></html>"""


# ─────────────────────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────────────────────

#if __name__ == "__main__":
#    print("Initialising database…")
#    init_db()
#    print(f"Starting ExamPortal on http://localhost:{PORT}")
#    print()
#    print("  Default logins:")
#    print("  ┌─────────────────────────────────────────┐")
#    print("  │ admin@school.com    / Admin123   (Admin) │")
#    print("  │ teacher@school.com  / Teacher123         │")
#    print("  │ student@school.com  / Student123         │")
#    print("  └─────────────────────────────────────────┘")
#    print()
#    print("  Press Ctrl+C to stop.")
#    print()
#
#    server = http.server.ThreadingHTTPServer(("", PORT), Handler)
#    try:
#        server.serve_forever()
#    except KeyboardInterrupt:
#        print("\nStopped.")

if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 8000))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Server running on port {port}")
    server.serve_forever()
