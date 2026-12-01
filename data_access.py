"""All reads of university data go through this file.

For a real deployment, replace the bodies of these functions with calls to the
student information system (SIS), the registrar's catalog API, and the schedule
of classes. The rest of the app only depends on the shapes returned here.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from bs4 import BeautifulSoup
from werkzeug.security import check_password_hash, generate_password_hash

import config

_DUMMY_HASH = generate_password_hash("not-a-real-password")  # evens out login timing for unknown users
_OFFERED_MARKS = {"✓", "✔", "yes", "y", "x", "offered"}
_TRANSCRIPT_FIELDS = [
    "SHACRSE_TERM_CODE",
    "SHACRSE_SUBJ_CODE",
    "SHACRSE_CRSE_NUMB",
    "SHACRSE_CRN",
    "SHACRSE_TITLE",
    "SHACRSE_GRDE_CODE",
    "SHACRSE_CREDIT_HOURS",
    "SHACRSE_RPT_IND",
]
_TERM_SEASONS = {"10": "Spring", "50": "Summer", "80": "Fall"}


_runtime_copy: Path | None = None


def _runtime_db_path() -> Path:
    """Use the checked-in database, or a writable copy when the bundle is read-only.

    Vercel serves the deployment from a read-only filesystem. SQLite still needs a
    writable file for logins that save a plan, so the first connection copies the
    database under the temp directory. A normal local checkout is already writable
    and keeps using data/university.db.
    """
    global _runtime_copy
    source = config.DB_PATH
    if os.access(source.parent, os.W_OK):
        return source
    if _runtime_copy is None:
        runtime = Path(os.environ.get("TMPDIR") or "/tmp") / "planner-university.db"
        shutil.copy2(source, runtime)
        _runtime_copy = runtime
    return _runtime_copy


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_runtime_db_path())
    conn.row_factory = sqlite3.Row
    return conn


def authenticate(username: str, password: str) -> dict | None:
    """Return the student record for valid credentials, otherwise None."""
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT * FROM students WHERE username = ? COLLATE NOCASE", (username.strip(),)
        ).fetchone()
    if row is None:
        check_password_hash(_DUMMY_HASH, password)
        return None
    if not check_password_hash(row["password_hash"], password):
        return None
    return _student_dict(row)


def get_student(student_id: int) -> dict:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    if row is None:
        raise LookupError(f"No student with id {student_id}")
    return _student_dict(row)


def _student_dict(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "username", "full_name", "student_type", "intended_major", "entry_term")}


def get_transcript(student_id: int) -> list[dict]:
    """Read the student's export-format CSV from data/banner_{username}.csv."""
    with closing(_connect()) as conn:
        student = conn.execute("SELECT username FROM students WHERE id = ?", (student_id,)).fetchone()
    if student is None:
        raise LookupError(f"No student with id {student_id}")
    path = config.DATA_DIR / f"banner_{student['username']}.csv"
    return _read_transcript_csv(path)


def _read_transcript_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != _TRANSCRIPT_FIELDS:
            raise ValueError(
                f"{path} must have exactly these columns in order: {','.join(_TRANSCRIPT_FIELDS)}"
            )
        transcript = []
        for line_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(f"{path}:{line_number} has more columns than the transcript export format")
            term_code = (row["SHACRSE_TERM_CODE"] or "").strip()
            subject = (row["SHACRSE_SUBJ_CODE"] or "").strip().upper()
            course_number = (row["SHACRSE_CRSE_NUMB"] or "").strip().upper()
            title = (row["SHACRSE_TITLE"] or "").strip()
            grade = (row["SHACRSE_GRDE_CODE"] or "").strip().upper()
            report_indicator = (row["SHACRSE_RPT_IND"] or "").strip()
            if not all((term_code, subject, course_number, title, grade)):
                raise ValueError(f"{path}:{line_number} is missing a required transcript value")
            if term_code == "000000":
                term = "AP Exam"
            elif len(term_code) == 6 and term_code.isdigit() and term_code[-2:] in _TERM_SEASONS:
                term = f"{_TERM_SEASONS[term_code[-2:]]} {term_code[:4]}"
            else:
                raise ValueError(f"{path}:{line_number} has unsupported term code {term_code!r}")
            try:
                credit_value = Decimal((row["SHACRSE_CREDIT_HOURS"] or "").strip())
            except InvalidOperation as exc:
                raise ValueError(f"{path}:{line_number} has invalid credit hours") from exc
            if not credit_value.is_finite() or credit_value < 0:
                raise ValueError(f"{path}:{line_number} has invalid credit hours")
            credits = int(credit_value) if credit_value == credit_value.to_integral_value() else float(credit_value)
            source = {"T": "AP", "P": "transfer"}.get(grade, "institution")
            transcript.append({
                "course_code": format_course_code(subject, course_number),
                "term": term,
                "grade": grade,
                "credits": credits,
                "source": source,
                "crn": (row["SHACRSE_CRN"] or "").strip(),
                "title": title,
                "report_indicator": report_indicator,
            })
    return transcript


def _ensure_tentative_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tentative_plan (student_id INTEGER PRIMARY KEY, major TEXT NOT NULL,"
        " plan_json TEXT NOT NULL, approved_at TEXT NOT NULL)")
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(tentative_plan)")}
    for column, ddl in (("review_status", "TEXT NOT NULL DEFAULT 'pending'"), ("review_reason", "TEXT"),
                        ("reviewed_at", "TEXT"), ("reviewed_by", "INTEGER")):
        if column not in existing:
            conn.execute(f"ALTER TABLE tentative_plan ADD COLUMN {column} {ddl}")


def save_tentative_plan(student_id: int, major: str, plan: dict) -> str:
    """Replace the student's single tentative plan (and reset its advisor review).
    Returns the approval timestamp (UTC ISO)."""
    approved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with closing(_connect()) as conn, conn:
        _ensure_tentative_table(conn)
        conn.execute(
            "INSERT OR REPLACE INTO tentative_plan (student_id, major, plan_json, approved_at) VALUES (?, ?, ?, ?)",
            (student_id, major, json.dumps(plan), approved_at))
    return approved_at


def get_tentative_plan(student_id: int) -> dict | None:
    """Includes advisor review: review_status is 'pending', 'approved', or 'rejected'."""
    with closing(_connect()) as conn, conn:
        _ensure_tentative_table(conn)
        row = conn.execute("SELECT * FROM tentative_plan WHERE student_id = ?", (student_id,)).fetchone()
    if row is None:
        return None
    return {"major": row["major"], "plan": json.loads(row["plan_json"]), "approved_at": row["approved_at"],
            "review_status": row["review_status"], "review_reason": row["review_reason"],
            "reviewed_at": row["reviewed_at"]}


def authenticate_advisor(username: str, password: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT * FROM advisors WHERE username = ? COLLATE NOCASE", (username.strip(),)).fetchone()
    if row is None:
        check_password_hash(_DUMMY_HASH, password)
        return None
    if not check_password_hash(row["password_hash"], password):
        return None
    return _advisor_dict(row)


def get_advisor(advisor_id: int) -> dict:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM advisors WHERE id = ?", (advisor_id,)).fetchone()
    if row is None:
        raise LookupError(f"No advisor with id {advisor_id}")
    return _advisor_dict(row)


def _advisor_dict(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "username", "full_name", "last_name_from", "last_name_to")}


def _last_name(full_name: str) -> str:
    parts = full_name.split()
    return parts[-1] if parts else ""


def in_caseload(advisor: dict, student: dict) -> bool:
    """Caseload is every student whose last-name initial falls in the advisor's letter range."""
    initial = _last_name(student["full_name"])[:1].upper()
    return bool(initial) and advisor["last_name_from"].upper() <= initial <= advisor["last_name_to"].upper()


def list_caseload(advisor_id: int) -> list[dict]:
    """Caseload students (sorted by last name) with their tentative-plan review status, if any."""
    advisor = get_advisor(advisor_id)
    with closing(_connect()) as conn, conn:
        _ensure_tentative_table(conn)
        students = [_student_dict(r) for r in conn.execute("SELECT * FROM students")]
        reviews = {r["student_id"]: r["review_status"]
                   for r in conn.execute("SELECT student_id, review_status FROM tentative_plan")}
    mine = [s for s in students if in_caseload(advisor, s)]
    mine.sort(key=lambda s: (_last_name(s["full_name"]).lower(), s["full_name"].lower()))
    return [dict(s, review_status=reviews.get(s["id"])) for s in mine]


def list_pending_advisor_plans(advisor_id: int) -> list[dict]:
    """Latest pending tentative plans for students in an advisor's caseload."""
    advisor = get_advisor(advisor_id)
    with closing(_connect()) as conn, conn:
        _ensure_tentative_table(conn)
        rows = conn.execute(
            "SELECT s.id, s.username, s.full_name, s.student_type, s.intended_major, s.entry_term,"
            " t.major, t.approved_at"
            " FROM tentative_plan t"
            " JOIN students s ON s.id = t.student_id"
            " WHERE t.review_status = 'pending'"
            " ORDER BY t.approved_at DESC"
        ).fetchall()
    students = [_student_dict(row) | {"plan_major": row["major"], "approved_at": row["approved_at"]}
                for row in rows]
    return [student for student in students if in_caseload(advisor, student)]


def review_tentative_plan(student_id: int, advisor_id: int, decision: str, reason: str = "") -> bool:
    """Record an advisor's decision ('approved' or 'rejected') on the student's tentative plan.

    A rejection keeps the schedule and stores the advisor's reason.
    Returns False when the student has no plan, or the plan is no longer pending.
    A rejected plan cannot be approved until the student submits a new one.
    """
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")
    reviewed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with closing(_connect()) as conn, conn:
        _ensure_tentative_table(conn)
        cur = conn.execute(
            "UPDATE tentative_plan SET review_status = ?, review_reason = ?, reviewed_at = ?, reviewed_by = ?"
            " WHERE student_id = ? AND review_status = 'pending'",
            (decision, reason if decision == "rejected" else None, reviewed_at, advisor_id, student_id))
    return cur.rowcount > 0


def format_course_code(subject: str, number: str) -> str:
    """Join Banner subject and number.

    Mock codes concatenate (`CS` + `101` = `CS101`). Numeric CMU codes keep the
    catalog hyphen (`15` + `122` = `15-122`). `offerings_cmu.html` stores the
    same course as `15122`; join keys go through `normalize_code`.
    """
    if subject.isdigit() and number.isdigit():
        return f"{subject}-{number}"
    return subject + number


def load_catalog() -> dict[str, dict]:
    """{code: {code, title, credits, prereqs, description}}.

    CMU entries also carry `units` (mirrored into `credits`) and and/or prereq trees.
    """
    if config.uses_units():
        from datasets import load_cmu_catalog
        return load_cmu_catalog()
    return json.loads(config.CATALOG_PATH.read_text(encoding="utf-8"))


def load_majors() -> dict[str, dict]:
    """{major name: {degree, total_credits, min_grade, min_grade_applies_to,
    required_courses, groups: [{name, choose, options}]}}"""
    if config.uses_units():
        from datasets import load_cmu_majors
        return load_cmu_majors()
    return json.loads(config.MAJORS_PATH.read_text(encoding="utf-8"))


def load_offerings() -> dict[str, dict]:
    """Parse offerings into {code: {title, terms: [...], schedule: {term: ...}}}.

    Each term has separate Days, Start, and End columns. Days are comma-separated
    weekday abbreviations; times use 24-hour HH:MM format.
    CMU offerings are keyed by catalog codes (`15-122`), normalized from `15122`.
    """
    if config.uses_units():
        from datasets import load_cmu_offerings
        return load_cmu_offerings()
    soup = BeautifulSoup(config.OFFERINGS_PATH.read_text(encoding="utf-8"), "html.parser")
    table = soup.find("table", id="offerings") or soup.find("table")
    if table is None:
        raise ValueError("offerings HTML contains no <table>")
    headers = [th.get_text(strip=True).lower() for th in table.find_all("th")]
    result: dict[str, dict] = {}
    for tr in table.find_all("tr"):
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        if not cells:
            continue
        row = dict(zip(headers, cells))
        code = row.get("course", "").upper()
        if not code:
            continue
        terms = []
        schedule = {}
        for season in ("Fall", "Spring", "Summer"):
            if row.get(season.lower(), "").lower() not in _OFFERED_MARKS:
                continue
            terms.append(season)
            days = [day.strip() for day in row.get(f"{season.lower()} days", "").split(",") if day.strip()]
            start = row.get(f"{season.lower()} start", "").strip()
            end = row.get(f"{season.lower()} end", "").strip()
            schedule[season] = {"days": days, "start": start, "end": end}
        result[code] = {"title": row.get("title", ""), "terms": terms, "schedule": schedule}
    return result
