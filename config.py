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

# --- Model ---
MODEL = os.environ.get("OPENAI_MODEL", "gpt-5.4-mini") # o4-mini was deprecated on 10/23/2026
MAX_COMPLETION_TOKENS = 12000
MAX_AGENT_TURNS = 25   # model calls per plan (tool rounds + repair rounds)
MAX_REPAIRS = 2        # times we send validation errors back to the model
DEFAULT_SCHEDULE_COUNT = 2
MAX_SCHEDULE_COUNT = 3

# --- Academic calendar ---
CURRENT_TERM = "Fall 2026"             # term in progress right now
NEW_STUDENT_START_TERM = "Fall 2027"   # first term for students with no college history

# --- Credit-load rules ---
MIN_CREDITS_PER_TERM = 12   # below this in a non-final Fall/Spring term -> warning
MAX_CREDITS_PER_TERM = 18   # above this -> error
MAX_SUMMER_CREDITS = 9      # above this in a Summer term -> error
