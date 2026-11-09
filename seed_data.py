"""Generate demo data: catalog, majors, offerings HTML, and a SQLite DB with demo students.

Run:  python seed_data.py      (safe to re-run; it rebuilds everything)
"""
import json
import shutil
import sqlite3
from contextlib import closing

from werkzeug.security import generate_password_hash

import config

# code, title, credits, prerequisites, offered (F=Fall, S=Spring, U=Summer), description
COURSES = [
    # Computer Science
    ("CS101", "Introduction to Programming", 4, [], "FSU", "Programming fundamentals in Python."),
    ("CS102", "Data Structures", 4, ["CS101"], "FS", "Lists, trees, graphs, hashing, and complexity."),
    ("CS201", "Computer Organization", 3, ["CS101"], "F", "Digital logic, assembly, memory, and architecture."),
    ("CS210", "Algorithms", 3, ["CS102", "MATH210"], "S", "Algorithm design and analysis."),
    ("CS220", "Software Engineering", 3, ["CS102"], "F", "Team-based software design, testing, and process."),
    ("CS301", "Operating Systems", 3, ["CS201", "CS102"], "S", "Processes, scheduling, memory, and file systems."),
    ("CS310", "Database Systems", 3, ["CS102"], "F", "Relational modeling, SQL, and transactions."),
    ("CS320", "Programming Languages", 3, ["CS210"], "S", "Language design, parsing, and paradigms."),
    ("CS330", "Computer Networks", 3, ["CS201"], "F", "Network layers, protocols, and sockets."),
    ("CS340", "Artificial Intelligence", 3, ["CS210"], "S", "Search, logic, planning, and learning agents."),
    ("CS350", "Machine Learning", 3, ["CS210", "MATH230"], "F", "Supervised and unsupervised learning."),
    ("CS360", "Cybersecurity", 3, ["CS301"], "F", "Threat models, cryptography, and secure design."),
    ("CS370", "Computer Graphics", 3, ["CS210", "MATH102"], "S", "Rendering, transforms, and shading."),
    ("CS380", "Human-Computer Interaction", 3, ["CS220"], "F", "Usable interface design and evaluation."),
    ("CS401", "Senior Capstone I", 3, ["CS220", "CS301"], "F", "Capstone project proposal and design."),
    ("CS402", "Senior Capstone II", 3, ["CS401"], "S", "Capstone implementation and presentation."),
    # Mathematics
    ("MATH101", "Calculus I", 4, [], "FSU", "Limits, derivatives, and integrals."),
    ("MATH102", "Calculus II", 4, ["MATH101"], "FS", "Integration techniques and series."),
    ("MATH201", "Calculus III", 4, ["MATH102"], "FS", "Multivariable calculus."),
    ("MATH210", "Discrete Mathematics", 3, ["MATH101"], "FS", "Logic, proofs, counting, and graphs."),
    ("MATH220", "Linear Algebra", 3, ["MATH101"], "FS", "Vector spaces and linear maps."),
    ("MATH230", "Probability and Statistics", 3, [], "FSU", "Probability, inference, and data analysis."),
    ("MATH301", "Real Analysis I", 3, ["MATH201", "MATH210"], "F", "Rigorous treatment of limits and continuity."),
    ("MATH302", "Abstract Algebra", 3, ["MATH210", "MATH220"], "S", "Groups, rings, and fields."),
    ("MATH310", "Differential Equations", 3, ["MATH201"], "S", "Ordinary differential equations."),
    ("MATH320", "Mathematical Probability", 3, ["MATH201"], "F", "Probability theory with calculus."),
    ("MATH330", "Numerical Analysis", 3, ["MATH201", "MATH220"], "S", "Numerical methods and error analysis."),
    ("MATH340", "Complex Analysis", 3, ["MATH301"], "S", "Functions of a complex variable."),
    ("MATH350", "Graph Theory", 3, ["MATH210"], "F", "Graphs, networks, and algorithms."),
    ("MATH360", "Number Theory", 3, ["MATH210"], "S", "Divisibility, congruences, and primes."),
    ("MATH401", "Senior Seminar", 3, ["MATH301"], "S", "Capstone seminar in mathematics."),
    # General education and electives
    ("ENG101", "Composition", 3, [], "FSU", "College-level writing."),
    ("ENG102", "Writing and Rhetoric", 3, ["ENG101"], "FSU", "Argument and research writing."),
    ("COMM101", "Public Speaking", 3, [], "FS", "Preparing and delivering speeches."),
    ("HIST101", "World History", 3, [], "FSU", "Global history survey."),
    ("HIST110", "United States History", 3, [], "FS", "U.S. history survey."),
    ("PHIL101", "Introduction to Philosophy", 3, [], "FSU", "Major questions and methods in philosophy."),
    ("PHIL210", "Ethics", 3, [], "S", "Moral theory and applied ethics."),
    ("ART101", "Art Appreciation", 3, [], "FS", "Visual art across cultures."),
    ("MUS101", "Music Appreciation", 3, [], "FS", "Listening to and understanding music."),
    ("THEA101", "Introduction to Theatre", 3, [], "F", "Theatre history and practice."),
    ("LANG101", "Elementary Spanish I", 3, [], "FS", "Beginning Spanish."),
    ("LANG102", "Elementary Spanish II", 3, ["LANG101"], "S", "Continuing Spanish."),
    ("PSY101", "Introduction to Psychology", 3, [], "FSU", "Survey of psychology."),
    ("SOC101", "Introduction to Sociology", 3, [], "FS", "Society, groups, and institutions."),
    ("ECON101", "Principles of Microeconomics", 3, [], "FS", "Markets, prices, and decisions."),
    ("POLS101", "American Government", 3, [], "FS", "U.S. political institutions."),
    ("ANTH101", "Cultural Anthropology", 3, [], "F", "Human cultures and diversity."),
    ("PHYS101", "General Physics I", 4, ["MATH101"], "F", "Mechanics, with lab."),
    ("BIOL101", "General Biology I", 4, [], "FS", "Cells, genetics, and evolution, with lab."),
    ("CHEM101", "General Chemistry I", 4, [], "FS", "Atoms, bonding, and reactions, with lab."),
    ("BUS101", "Introduction to Business", 3, [], "FSU", "Foundations of business."),
    ("WRIT210", "Technical Writing", 3, ["ENG102"], "FS", "Writing for technical audiences."),
]

GEN_ED_REQUIRED = ["ENG101", "ENG102", "COMM101"]
GEN_ED_GROUPS = [
    {"name": "Humanities", "choose": 3,
     "options": ["HIST101", "HIST110", "PHIL101", "PHIL210", "ART101", "MUS101", "THEA101", "LANG101"]},
    {"name": "Social Science", "choose": 2, "options": ["PSY101", "SOC101", "ECON101", "POLS101", "ANTH101"]},
    {"name": "Natural Science (with lab)", "choose": 2, "options": ["PHYS101", "BIOL101", "CHEM101"]},
]

CS_COURSES = ["CS101", "CS102", "CS201", "CS210", "CS220", "CS301", "CS310", "CS320", "CS330",
              "CS401", "CS402", "MATH101", "MATH102", "MATH210", "MATH230"]
MATH_COURSES = ["CS101", "MATH101", "MATH102", "MATH201", "MATH210", "MATH220", "MATH230",
                "MATH301", "MATH302", "MATH310", "MATH320", "MATH401"]

MAJORS = {
    "Computer Science": {
        "degree": "B.S.", "total_credits": 120, "min_grade": "C",
        "min_grade_applies_to": CS_COURSES,
        "required_courses": CS_COURSES + GEN_ED_REQUIRED,
        "groups": [{"name": "CS Electives", "choose": 3,
                    "options": ["CS340", "CS350", "CS360", "CS370", "CS380"]}] + GEN_ED_GROUPS,
    },
    "Mathematics": {
        "degree": "B.S.", "total_credits": 120, "min_grade": "C",
        "min_grade_applies_to": MATH_COURSES,
        "required_courses": MATH_COURSES + GEN_ED_REQUIRED,
        "groups": [{"name": "Advanced Math Electives", "choose": 3,
                    "options": ["MATH330", "MATH340", "MATH350", "MATH360"]}] + GEN_ED_GROUPS,
    },
}

# username, password, full name, type, intended major, entry term
MOCK_STUDENTS = [
    ("alex.rivera", "demo-pass-1", "Alex Rivera", "current", "Computer Science", "Fall 2024"),
    ("jamie.chen", "demo-pass-2", "Jamie Chen", "incoming", "Mathematics", "Fall 2027"),
    ("sam.okafor", "demo-pass-3", "Sam Okafor", "current", "Computer Science", "Fall 2025"),
]


def cmu_demo_students() -> list[tuple]:
    """Fictional CMU logins. Transcripts live in data/cmu/synthetic and are copied to data/banner_<user>.csv."""
    from gen_cmu_students import _STUDENTS
    accounts = []
    for index, student in enumerate(_STUDENTS, start=1):
        kind = "incoming" if student["scenario"] == "freshman" else "current"
        accounts.append((
            student["id"],
            f"demo-pass-cmu-{index}",
            student["name"],
            kind,
            student["major"],
            student["entry_term"],
        ))
    return accounts


STUDENTS = MOCK_STUDENTS + cmu_demo_students()


def _install_cmu_transcripts() -> None:
    from gen_cmu_students import OUT_DIR, generate
    generate()
    for username, *_ in cmu_demo_students():
        source = OUT_DIR / f"banner_{username}.csv"
        shutil.copyfile(source, config.DATA_DIR / f"banner_{username}.csv")

# username, password, full name, caseload first letter, caseload last letter (by student last name)
ADVISORS = [
    ("advisor.ahmed", "advisor-pass-1", "Dr. Priya Ahmed", "A", "L"),
    ("advisor.brooks", "advisor-pass-2", "Dr. Marcus Brooks", "M", "Z"),
]

def _offerings_html() -> str:
    mark = lambda flag: "✓" if flag else ""
    meeting_slots = [
        (("Mon", "Wed", "Fri"), f"{hour:02d}:00", f"{hour:02d}:50")
        for hour in (9, 10, 11, 13, 14, 15)
    ] + [
        (("Tue", "Thu"), f"{hour:02d}:00", f"{hour:02d}:50")
        for hour in (9, 10, 11, 13, 14, 15)
    ]

    def meeting_cells(index, offered):
        if not offered:
            return "<td></td><td></td><td></td>"
        days, start, end = meeting_slots[index % len(meeting_slots)]
        return f"<td>{', '.join(days)}</td><td>{start}</td><td>{end}</td>"

    rows = "\n".join(
        f"      <tr><td>{code}</td><td>{title}</td>"
        + "".join(f"<td>{mark(season_code in off)}</td>{meeting_cells(index, season_code in off)}"
                  for season_code in ("F", "S", "U"))
        + "</tr>"
        for index, (code, title, _cr, _pre, off, _d) in enumerate(COURSES)
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Course Offerings by Semester</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 2rem; }}
    table {{ border-collapse: collapse; }}
    th, td {{ border: 1px solid #ccc; padding: .35rem .7rem; text-align: left; }}
    th {{ background: #f3f3f3; }}
    td:nth-child(n+3) {{ text-align: center; }}
  </style>
</head>
<body>
  <h1>Course Offerings by Semester</h1>
  <p>A check mark means the course is offered in that semester. Meeting days and times are local, weekly 24-hour times. The pattern repeats every academic year.</p>
  <table id="offerings">
    <thead>
      <tr><th>Course</th><th>Title</th>
          <th>Fall</th><th>Fall Days</th><th>Fall Start</th><th>Fall End</th>
          <th>Spring</th><th>Spring Days</th><th>Spring Start</th><th>Spring End</th>
          <th>Summer</th><th>Summer Days</th><th>Summer Start</th><th>Summer End</th></tr>
    </thead>
    <tbody>
{rows}
    </tbody>
  </table>
</body>
</html>
"""


def seed() -> None:
    config.DATA_DIR.mkdir(exist_ok=True)
    _install_cmu_transcripts()
    catalog = {code: {"code": code, "title": title, "credits": cr, "prereqs": pre, "description": desc}
               for code, title, cr, pre, _off, desc in COURSES}
    config.CATALOG_PATH.write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    config.MAJORS_PATH.write_text(json.dumps(MAJORS, indent=2), encoding="utf-8")
    config.OFFERINGS_PATH.write_text(_offerings_html(), encoding="utf-8")

    config.DB_PATH.unlink(missing_ok=True)
    with closing(sqlite3.connect(config.DB_PATH)) as conn, conn:
        conn.executescript("""
            CREATE TABLE students (
                id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL, student_type TEXT NOT NULL, intended_major TEXT, entry_term TEXT);
            CREATE TABLE advisors (
                id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL, last_name_from TEXT NOT NULL, last_name_to TEXT NOT NULL);
        """)
        for username, password, name, first, last in ADVISORS:
            conn.execute(
                "INSERT INTO advisors (username, password_hash, full_name, last_name_from, last_name_to)"
                " VALUES (?, ?, ?, ?, ?)", (username, generate_password_hash(password), name, first, last))
        for username, password, name, stype, major, entry in STUDENTS:
            conn.execute(
                "INSERT INTO students (username, password_hash, full_name, student_type, intended_major, entry_term)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (username, generate_password_hash(password), name, stype, major, entry))


if __name__ == "__main__":
    seed()
    print(f"Seeded {len(COURSES)} courses, {len(MAJORS)} majors, {len(STUDENTS)} students into {config.DATA_DIR}")
    print("Demo logins (mock catalog is the default; CMU logins need PLANNER_DATASET=cmu):")
    for username, password, name, *_ in STUDENTS:
        print(f"  {username} / {password}   ({name})")
