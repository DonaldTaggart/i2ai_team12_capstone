"""Flask web app: simple login page + major picker + plan display.

Run:  configure OPENAI_API_KEY in .env or the environment, then python app.py.
"""
import logging
import os
import hashlib
import secrets
import threading
from collections import OrderedDict
from functools import wraps
from pathlib import Path

import openai
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, session, url_for

load_dotenv(Path(__file__).resolve().parent / ".env")

import config
import data_access as da
import rules
from agent import PlanError, enrich_plan_rationales, revise_plan, start_conversation
from solver_tool import explain_if_infeasible
from student_copy import progress_cards, student_notes

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("planner.app")

app = Flask(__name__)
# Sessions end whenever the server restarts unless FLASK_SECRET_KEY is set.
_session_secret = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
if config.SESSION_RESET_TOKEN_PATH.is_file():
    _session_reset_token = config.SESSION_RESET_TOKEN_PATH.read_bytes()
    _session_secret = hashlib.sha256(
        _session_secret.encode() + _session_reset_token
    ).hexdigest()
app.secret_key = _session_secret
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
if os.environ.get("VERCEL"):
    app.config["SESSION_COOKIE_SECURE"] = True


# In-memory chat state (single process; lost on restart). Keyed by an unguessable id and owner-checked.
CONVERSATIONS = OrderedDict()
CONV_LOCK = threading.Lock()
MAX_CONVERSATIONS = 200
MAX_TURNS = 20


def _store_conversation(conv) -> str:
    cid = secrets.token_urlsafe(16)
    with CONV_LOCK:
        CONVERSATIONS[cid] = conv
        while len(CONVERSATIONS) > MAX_CONVERSATIONS:
            CONVERSATIONS.popitem(last=False)
    return cid


def _get_conversation(cid):
    with CONV_LOCK:
        conv = CONVERSATIONS.get(cid) if isinstance(cid, str) else None
    if conv is None or conv.student_id != session.get("student_id"):
        return None
    return conv


def _openai_error_response():
    log.exception("OpenAI API error")
    return jsonify(error="The planning service is unavailable right now. Check the API key and try again."), 502


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "student_id" not in session:
            if request.path.startswith("/api/"):
                return jsonify(error="Please log in again."), 401
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def advisor_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "advisor_id" not in session:
            if request.path.startswith("/api/"):
                return jsonify(error="Please log in again."), 401
            return redirect(url_for("login", role="advisor"))
        return view(*args, **kwargs)
    return wrapped


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    role = "advisor" if (request.values.get("role") == "advisor") else "student"
    if request.method == "POST":
        username, password = request.form.get("username", ""), request.form.get("password", "")
        if role == "advisor":
            user = da.authenticate_advisor(username, password)
            if user:
                session.clear()
                session["advisor_id"] = user["id"]
                return redirect(url_for("advisor_page"))
        else:
            user = da.authenticate(username, password)
            if user:
                session.clear()
                session["student_id"] = user["id"]
                return redirect(url_for("index"))
        error = "Invalid username or password."
    return render_template("login.html", error=error, role=role), (401 if error else 200)


@app.post("/logout")
def logout():
    was_advisor = "advisor_id" in session
    session.clear()
    return redirect(url_for("login", role="advisor") if was_advisor else url_for("login"))


def _caseload_student(student_id):
    """The student if they are in the signed-in advisor's caseload, else None."""
    advisor = da.get_advisor(session["advisor_id"])
    try:
        student = da.get_student(student_id)
    except LookupError:
        return None
    return student if da.in_caseload(advisor, student) else None


def _pace_for_student(student: dict) -> dict | None:
    major_name = student.get("intended_major") or ""
    major = da.load_majors().get(major_name)
    if not major or not student.get("entry_term"):
        return None
    states = rules.course_states(
        da.get_transcript(student["id"]),
        set(major.get("min_grade_applies_to") or []),
        major.get("min_grade", "C"),
    )
    totals = rules.workload_totals(states)
    return rules.degree_pace(
        student["entry_term"], config.CURRENT_TERM,
        totals["earned"], config.graduation_total(major), totals["in_progress"],
        unit_name=config.workload()["name"],
    )


def _tentative_plan_with_rationales(student_id):
    tentative = da.get_tentative_plan(student_id)
    if not tentative:
        return None
    major_name = tentative["major"]
    major = da.load_majors().get(major_name)
    enrich_plan_rationales(
        tentative["plan"],
        da.load_catalog(),
        major,
        major_name,
    )
    plan = tentative.get("plan")
    if isinstance(plan, dict):
        plan["notes"] = student_notes(
            plan.get("notes"),
            (major or {}).get("unit_budgets"),
            config.workload()["name"],
        )
    return tentative


@app.get("/advisor")
@advisor_required
def advisor_page():
    workload = config.workload()
    return render_template("advisor.html", advisor=da.get_advisor(session["advisor_id"]),
                           unit_name=workload["name"], workload=workload)


def _in_active_catalog(student: dict) -> bool:
    """In the units dataset, hide leftover demo accounts from the other catalog."""
    if not config.uses_units():
        return True
    return (student.get("intended_major") or "") in da.load_majors()


@app.get("/api/advisor/students")
@advisor_required
def api_advisor_students():
    advisor_id = session["advisor_id"]
    students = [student for student in da.list_caseload(advisor_id) if _in_active_catalog(student)]
    for student in students:
        pace = _pace_for_student(student)
        student["pace"] = None if pace is None else {
            "status": pace["status"],
            "label": pace["label"],
            "earned": pace["earned"],
            "expected": pace["expected"],
            "degree_total": pace["degree_total"],
            "expected_graduation": pace["expected_graduation"],
            "rule": pace["rule"],
        }
    return jsonify(
        students=students,
        pending_alerts=[
            student for student in da.list_pending_advisor_plans(advisor_id)
            if _in_active_catalog(student)
        ],
    )


@app.get("/api/advisor/students/<int:student_id>/plan")
@advisor_required
def api_advisor_student_plan(student_id):
    student = _caseload_student(student_id)
    if student is None:
        return jsonify(error="Student not found in your caseload."), 404
    return jsonify(
        student=student,
        tentative=_tentative_plan_with_rationales(student_id),
        pace=_pace_for_student(student),
    )


@app.post("/api/advisor/students/<int:student_id>/review")
@advisor_required
def api_advisor_review(student_id):
    if _caseload_student(student_id) is None:
        return jsonify(error="Student not found in your caseload."), 404
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    reason = str(data.get("reason", "")).strip()[:1000]
    if decision not in ("approve", "reject"):
        return jsonify(error="Decision must be approve or reject."), 400
    if decision == "reject" and not reason:
        return jsonify(error="Please explain why the plan is being rejected."), 400
    current = da.get_tentative_plan(student_id)
    if not current:
        return jsonify(error="This student has no plan awaiting review."), 409
    if current.get("review_status") != "pending":
        if current.get("review_status") == "rejected" and decision == "approve":
            return jsonify(error=(
                "This plan was rejected. The student has to submit a new plan before it can be approved."
            )), 409
        return jsonify(error="This plan has already been reviewed. Wait for a new student submission."), 409
    status = "approved" if decision == "approve" else "rejected"
    if not da.review_tentative_plan(student_id, session["advisor_id"], status, reason):
        return jsonify(error="This student has no plan awaiting review."), 409
    return jsonify(tentative=_tentative_plan_with_rationales(student_id))


@app.route("/")
@login_required
def index():
    student = da.get_student(session["student_id"])
    catalog = da.load_catalog()

    def sort_key(row):
        try:
            return rules.term_key(row["term"])
        except ValueError:
            return (0, -1)

    transcript = [dict(r, title=catalog.get(r["course_code"], {}).get("title") or r.get("title", ""))
                  for r in sorted(da.get_transcript(student["id"]), key=sort_key)]
    workload = config.workload()
    return render_template("index.html", student=student, majors=sorted(da.load_majors()), transcript=transcript,
                           unit_name=workload["name"], workload=workload)


@app.post("/api/plan")
@login_required
def api_plan():
    data = request.get_json(silent=True) or {}
    major = data.get("major")
    preferences = str(data.get("preferences", ""))[:500]
    if major not in da.load_majors():
        return jsonify(error="Please choose a valid major."), 400
    blocked = explain_if_infeasible(session["student_id"], major, preferences)
    if blocked:
        return jsonify(blocked), 422
    try:
        conv, result = start_conversation(session["student_id"], major, preferences)
    except PlanError as e:
        return jsonify(error=str(e)), 502
    except openai.OpenAIError:
        return _openai_error_response()
    result["conversation_id"] = _store_conversation(conv)
    result["turn"] = conv.turns
    result["schedule_count"] = conv.schedule_count
    return jsonify(result)


@app.post("/api/plan/feedback")
@login_required
def api_plan_feedback():
    data = request.get_json(silent=True) or {}
    feedback = str(data.get("feedback", "")).strip()[:1000]
    if not feedback:
        return jsonify(error="Please enter some feedback."), 400
    conv = _get_conversation(data.get("conversation_id"))
    if conv is None:
        return jsonify(error="That conversation was not found. Please generate a new plan."), 404
    if conv.turns >= MAX_TURNS:
        return jsonify(error="This conversation has reached its limit. Please start over."), 409
    blocked = explain_if_infeasible(session["student_id"], conv.major, feedback)
    if blocked:
        return jsonify(blocked), 422
    try:
        result = revise_plan(conv, feedback)
    except PlanError as e:
        return jsonify(error=str(e)), 502
    except openai.OpenAIError:
        return _openai_error_response()
    result["conversation_id"] = data["conversation_id"]
    result["turn"] = conv.turns
    result["schedule_count"] = conv.schedule_count
    return jsonify(result)


@app.get("/api/checklist")
@login_required
def api_checklist():
    majors = da.load_majors()
    major_name = request.args.get("major", "")
    if major_name not in majors:
        return jsonify(error="Please choose a valid major."), 400
    major = majors[major_name]
    student = da.get_student(session["student_id"])
    states = rules.course_states(da.get_transcript(student["id"]),
                                 set(major.get("min_grade_applies_to", [])), major.get("min_grade", "C"))
    checklist = rules.requirement_checklist(major, states, da.load_catalog())
    totals = rules.workload_totals(states)
    pace = rules.degree_pace(
        student.get("entry_term") or "", config.CURRENT_TERM,
        totals["earned"], config.graduation_total(major), totals["in_progress"],
        unit_name=config.workload()["name"],
    )
    return jsonify(
        major=major_name,
        pace=pace,
        cards=progress_cards(checklist, major),
        **checklist,
    )


@app.get("/api/plan/tentative")
@login_required
def api_tentative_get():
    return jsonify(tentative=_tentative_plan_with_rationales(session["student_id"]))


@app.post("/api/plan/approve")
@login_required
def api_plan_approve():
    data = request.get_json(silent=True) or {}
    conv = _get_conversation(data.get("conversation_id"))
    if conv is None:
        return jsonify(error="That conversation was not found. Please generate a new plan."), 404
    turn = data.get("turn")
    result = conv.results.get(turn) if isinstance(turn, int) and not isinstance(turn, bool) else None
    if result is None:
        return jsonify(error="That plan version was not found."), 404
    schedule_index = data.get("schedule_index")
    schedules = result.get("schedules", [])
    if (not isinstance(schedule_index, int) or isinstance(schedule_index, bool)
            or not 0 <= schedule_index < len(schedules)):
        return jsonify(error="Please choose a valid schedule alternative."), 400
    selected = schedules[schedule_index]
    if not selected["validation"]["valid"]:
        return jsonify(error="Only plans that pass every check can be approved."), 409
    da.save_tentative_plan(conv.student_id, conv.major, selected["plan"])
    tentative = _tentative_plan_with_rationales(conv.student_id)
    return jsonify(tentative=tentative, turn=turn, schedule_index=schedule_index)


if __name__ == "__main__":
    if not os.environ.get("OPENAI_API_KEY"):
        print("Warning: OPENAI_API_KEY is not set; plan generation will fail until it is.")
    app.run(host="127.0.0.1", port=5000, debug=False)
