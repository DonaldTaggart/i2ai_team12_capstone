"""Central settings. Everything a university would tweak lives here."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

# --- Data sources (swap these for real systems; see data_access.py) ---
DB_PATH = DATA_DIR / "university.db"          # students + transcripts
CATALOG_PATH = DATA_DIR / "catalog.json"      # course titles, credits, prerequisites
MAJORS_PATH = DATA_DIR / "majors.json"        # degree requirements per major
OFFERINGS_PATH = DATA_DIR / "offerings.html"  # which semesters each course is offered

# Second dataset (CMU catalog). Selected with PLANNER_DATASET=cmu; mock stays the default.
CMU_DIR = DATA_DIR / "cmu"
CMU_COURSES_PATH = CMU_DIR / "cmu_courses.json"
CMU_MAJORS_PATH = CMU_DIR / "cmu_majors.json"
CMU_OFFERINGS_PATH = DATA_DIR / "offerings_cmu.html"

# --- Model ---
# o4-mini was deprecated on 10/23/2026. Default model is the course gateway model;
# override with OPENAI_MODEL. OPENAI_BASE_URL points at the CMU AI Gateway unless overridden.
def model_name() -> str:
    return os.environ.get("OPENAI_MODEL", "gpt-6-luna")


def openai_base_url() -> str:
    return os.environ.get("OPENAI_BASE_URL", "https://ai-gateway.andrew.cmu.edu")


MODEL = model_name()
MAX_COMPLETION_TOKENS = 12000
MAX_AGENT_TURNS = 25   # model calls per plan (tool rounds + repair rounds)
MAX_REPAIRS = 2        # times we send validation errors back to the model
DEFAULT_SCHEDULE_COUNT = 2
MAX_SCHEDULE_COUNT = 3

# How different k alternatives must be, as a symmetric difference of (course, term)
# assignments. 1 excludes only an exact repeat; the default requires a real change.
def min_plan_assignment_distance() -> int:
    return int(os.environ.get("MIN_PLAN_ASSIGNMENT_DISTANCE", "4"))

# --- Academic calendar ---
CURRENT_TERM = "Fall 2026"             # term in progress right now
NEW_STUDENT_START_TERM = "Fall 2027"   # first term for students with no college history

# --- Credit-load rules (mock dataset) ---
MIN_CREDITS_PER_TERM = 12   # below this in a non-final Fall/Spring term -> warning
MAX_CREDITS_PER_TERM = 18   # above this -> error
MAX_SUMMER_CREDITS = 9      # above this in a Summer term -> error

# --- Unit-load rules (CMU dataset) ---
# Carnegie Mellon assigns units, not semester credit hours. The catalog states that
# three units equal one traditional semester credit hour.
# Source: Undergraduate Academic Regulations, "Units"
# http://coursecatalog.web.cmu.edu/aboutcmu/undergraduateacademicregulations/
#
# Full-time minimum is 36 units. Students registered full-time are expected to stay
# at or above 36; dropping below that requires the home associate dean.
# Source: same page, "Full-Time Status" / "Course Add/Drop/Withdrawal".
#
# SCS defines an overload as any schedule with more than 54 units in one semester.
# Overloads are not automatic; they need the advisor and the SCS associate dean.
# The planner therefore treats 54 as a hard per-term cap and does not schedule overloads.
# Source: School of Computer Science, "Overload"
# http://coursecatalog.web.cmu.edu/schools-colleges/schoolofcomputerscience/
# University-wide, an advisor may approve an overload of up to 12 units above the
# department's normal load; a larger overload needs the associate dean.
# Source: https://www.cmu.edu/hub/registrar/registration/course-overload.html
# and Undergraduate Academic Regulations, "Overloads".
#
# Summer sessions: undergraduates are limited to 24 units without advisor approval.
# Source: Undergraduate Academic Regulations, "Summer Classes"
# (Associate Deans' Council rule, stated on that page).
#
# Normal planning load of 45 units is derived, not a separately published cap:
# the HUB defines a normal load as degree units divided by the number of semesters
# the degree is expected to take. B.S. AI and B.S. CS are 360 units; SCS publishes
# four-year sample schedules (8 semesters), and 360/8 = 45. Confirm the expected
# length with the department if a student's catalog year differs.
#
# UNCONFIRMED / planner conventions:
# - The final planned term may fall below 36 units. The validator warns instead of
#   erroring, matching the mock "last term can be short" rule. CMU itself requires
#   associate-dean permission to drop below full-time; this is not automatic.
# - Graduation totals below come from each major page (360). CMU_GRADUATION_UNITS
#   overrides every CMU major when set. QPA, residency (180 units in four full-time
#   semesters), and entry-year catalog changes are not enforced.
# - offerings_cmu.html is a snapshot of meeting times, not the live Schedule of Classes.
#   Sections with a check mark but blank days/times are treated as offered with an
#   unknown meeting (overlap not checked).
def dataset_name() -> str:
    """Active dataset: 'mock' (default) or 'cmu'."""
    name = os.environ.get("PLANNER_DATASET", "mock").strip().lower()
    return name or "mock"


def uses_units() -> bool:
    return dataset_name() == "cmu"


def workload() -> dict:
    """Per-term caps and the name of the workload unit for the active dataset.

    Graduation totals live on each major (`total_credits` or `total_units`).
    CMU_GRADUATION_UNITS, when set, overrides CMU major totals.
    """
    if uses_units():
        return {
            "name": "units",
            "min_per_term": int(os.environ.get("MIN_UNITS_PER_TERM", "36")),
            "max_per_term": int(os.environ.get("MAX_UNITS_PER_TERM", "54")),
            "max_summer": int(os.environ.get("MAX_SUMMER_UNITS", "24")),
            "preferred_per_term": int(os.environ.get("PREFERRED_UNITS_PER_TERM", "45")),
            "elective_min": 1,
            "elective_max": int(os.environ.get("MAX_ELECTIVE_PLACEHOLDER_UNITS", "12")),
            "elective_default": 9,
            "overage_warn": int(os.environ.get("UNITS_OVERAGE_WARN", "12")),
            "placeholders_per_term": 4,
        }
    return {
        "name": "credits",
        "min_per_term": int(os.environ.get("MIN_CREDITS_PER_TERM", str(MIN_CREDITS_PER_TERM))),
        "max_per_term": int(os.environ.get("MAX_CREDITS_PER_TERM", str(MAX_CREDITS_PER_TERM))),
        "max_summer": int(os.environ.get("MAX_SUMMER_CREDITS", str(MAX_SUMMER_CREDITS))),
        "preferred_per_term": int(os.environ.get("PREFERRED_CREDITS_PER_TERM", "15")),
        "elective_min": 1,
        "elective_max": int(os.environ.get("MAX_ELECTIVE_PLACEHOLDER_CREDITS", "6")),
        "elective_default": 3,
        "overage_warn": 4,
        "placeholders_per_term": 2,
    }


def graduation_total(major: dict) -> int:
    """Degree total in the active workload unit. Env override applies to CMU only."""
    if uses_units():
        override = os.environ.get("CMU_GRADUATION_UNITS")
        if override:
            return int(override)
        if major.get("total_units") is not None:
            return int(major["total_units"])
    return int(major["total_credits"])


def course_amount(course: dict) -> int:
    """Workload of one catalog course (units on CMU, credits on the mock catalog)."""
    if uses_units() and course.get("units") is not None:
        return int(course["units"])
    return int(course["credits"])


# Goal-programming weights. The model picks a strength (low, medium, high).
# These integers stay in code. They apply to a credit-hour-normalized deviation:
# mock credit deviations are multiplied by 3, so 3 CMU units and 1 mock credit match.
#
# The preferred-load baseline sits between low and medium. A low request therefore
# will not push another term over the preferred load; medium and high will.
# High does not buy a later graduation. Only an explicit student trade-off does,
# and that costs at most the number of terms they allowed (default one).
#
# Chosen from the synthetic-student grid in SOLVER_README.md: medium reaches the
# full-time floor on a controlled packing fixture and on the CMU AI sophomore
# light-term case without delaying graduation, and low stays at the preferred load
# when lightening would overload another term.
def goal_strength_weights() -> dict:
    return {"low": 1, "medium": 6, "high": 18}


def goal_preferred_base_weight() -> int:
    return 3


def goal_friday_course_units() -> int:
    """How many workload units one Friday-meeting course counts as, before dataset scale."""
    return 12


def goal_deviation_scale() -> int:
    """3 CMU units == 1 mock credit, so mock deviations are scaled by 3."""
    return 1 if uses_units() else 3
