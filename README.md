# Degree Planner (prototype)

An OpenAI-powered agent that builds a semester-by-semester degree plan (4 years or longer) for incoming and current students. The student signs in, picks a major, and the agent reads their transcript, the major's requirements, and the course-offerings HTML to produce a plan that is checked against every rule before it is shown.

## Run it

```bash
python -m venv venv
source venv/bin/activate # or for Windows: .\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python seed_data.py                 # builds catalog, majors, offerings, and demo accounts in ./data
# Copy .env.example to .env and set OPENAI_API_KEY, or set it in the environment.
# Optional: OPENAI_MODEL (default gpt-6-luna)
# Optional: OPENAI_BASE_URL (default https://ai-gateway.andrew.cmu.edu)
# Optional: PLANNER_DATASET=mock|cmu (default mock)
python app.py                       # http://127.0.0.1:5000
python -m unittest discover -v      # tests need no API key
```

The web app loads `.env` from the repository root at startup, including when imported by a WSGI server. Existing environment variables take precedence. Keep `.env` private and untracked; other entry points do not automatically load it.

Demo logins (all passwords are demo values). The first three use the mock credit-hour catalog, which is the default. The eight `syn_cmu_*` accounts are fictional CMU students; run with `PLANNER_DATASET=cmu` so their page, solver, and checks use units. `python seed_data.py` creates every account and copies each CMU transcript to `data/banner_<username>.csv`.

| Username | Password | Scenario |
|---|---|---|
| `alex.rivera` | `demo-pass-1` | Current CS student, ~81 credits earned/in progress |
| `jamie.chen` | `demo-pass-2` | Incoming student, AP credit only, Mathematics |
| `sam.okafor` | `demo-pass-3` | Current CS student who earned a D+ in CS102 and must retake it |
| `syn_cmu_cs_fresh` | `demo-pass-cmu-1` | CMU CS freshman, empty transcript, starts Fall 2027 |
| `syn_cmu_cs_soph` | `demo-pass-cmu-2` | CMU CS sophomore on track |
| `syn_cmu_cs_retake` | `demo-pass-cmu-3` | CMU CS student who must retake 15-122 |
| `syn_cmu_cs_behind` | `demo-pass-cmu-4` | CMU CS student behind pace |
| `syn_cmu_ai_fresh` | `demo-pass-cmu-5` | CMU AI freshman, AP credit for 21-120 |
| `syn_cmu_ai_soph` | `demo-pass-cmu-6` | CMU AI sophomore on track |
| `syn_cmu_ai_retake` | `demo-pass-cmu-7` | CMU AI student who must retake 15-122 |
| `syn_cmu_ai_behind` | `demo-pass-cmu-8` | CMU AI student behind pace |

Advisor logins (use the **Advisor** tab on the sign-in page; caseload is decided by student last name):

| Username | Password | Caseload |
|---|---|---|
| `advisor.ahmed` | `advisor-pass-1` | Last names A–L (Chen) |
| `advisor.brooks` | `advisor-pass-2` | Last names M–Z (Okafor, Rivera) |

Advisors open `/advisor`, pick a caseload student, and approve or reject the student's tentative plan. Rejecting requires a reason; the student's tentative plan stays visible with that reason shown above it until they approve a new plan (which resets the review to pending). Re-run `python seed_data.py` to add the advisor accounts to an existing database.

## How it works

```
login page ──► Flask session (student_id) ──► /api/plan ──► agent.py (OpenAI tool-use loop)
                                                               │  6 tools (tools.py)
                                                               ▼
                                  data_access.py ─► per-student transcript CSV · SQLite accounts
                                                   catalog.json · majors.json · offerings.html
```

The tools:

1. `solve_schedule` – builds the alternatives. The agent is told to call this first with the logged-in student id and the student's preferences. The solver reads the transcript, major, catalog, and offerings itself.
2. `get_student_transcript` – courses, grades, workload, retakes needed, first plannable term
3. `get_major_requirements` – a compact view of the selected major and the student's progress
4. `get_course_offerings` – meetings for specific course codes or one term, paged. Omitting both returns a short error, not the offerings table.
5. `get_course_details` – title, workload, and prerequisites for up to 20 courses
6. `validate_plan` – checks prerequisites, offerings, meeting-time conflicts, workload limits, completed courses, degree requirements, and the degree total

Design choices worth knowing:

- **Schedule alternatives.** `/api/plan` returns two complete alternative degree plans by default. The student can request a count in Preferences (for example, “give me 3 alternatives”); requests for more than three are capped at three with a notice. Each alternative is independently checked against all planning rules, and the student can approve one selected alternative as their tentative plan.
- **Multi-turn feedback.** `/api/plan` starts a conversation and returns a `conversation_id`; the student can then send feedback or questions to `/api/plan/feedback`. The agent replies with the same number of revised alternatives plus a `reasoning` explanation for each, and every revision goes through the same validation and repair loop. Conversations are held in server memory (single process, lost on restart), tied to the signed-in student, and capped at 20 turns; replace with Redis or a database for production. A failed revision leaves the conversation unchanged so the student can retry.

- **Requirements checklist.** Between the transcript and the plan builder, `GET /api/checklist?major=` shows every required course and choose-group option as fulfilled, in progress, or not fulfilled (a course passed below the major's minimum grade is flagged "retake needed"). It refreshes when the major dropdown changes.
- **Tentative plan.** Each alternative that passes validation has an "Approve this alternative as my tentative plan" button (`POST /api/plan/approve`). The server saves the selected alternative (the client sends the conversation id, turn, and alternative index) in a `tentative_plan` SQLite table with one row per student, so approving again replaces the previous one. `GET /api/plan/tentative` returns it and the page shows it on load.
- **Course rationale.** Every scheduled course includes a runtime-generated requirement classification (university, department, major, or elective) and a major-specific explanation of its learning value. The rationale is shown in generated and tentative plans to both the student and their advisor. It is derived from the loaded degree and catalog data without changing source files under `data/`; older tentative-plan JSON is enriched when read.
- **The model never chooses the student.** The student id and major come from the server session, so a prompt can't pull up someone else's transcript.
- **Plans are verified in code, not trusted.** After the agent replies, the server re-runs `validate_plan` independently for every alternative; if there are errors they go back to the model for up to 2 repairs. Alternatives that still fail are shown with their failures listed.
- **Titles and workload shown in the UI come from the catalog** (and, for ELECTIVE placeholders, from the solver plan). The model does not choose those numbers. Mock mode says credits; `PLANNER_DATASET=cmu` says units, including the 36–54 unit term range.
- **Rules live in `rules.py`** (pure functions, fully unit-tested). Limits such as 12–18 credits per term are in `config.py`.
- **The planner calls the solver first.** `solve_schedule` (OR-Tools CP-SAT) builds plans the same `validate_plan` checks. The model explains that result and looks up a course only when it needs one code or one term. Relative phrases such as "junior spring" and "next fall" are resolved on the server from the student's entry year. A one-term maximum ("max 36 units in junior spring") is a hard cap. Other preferences are soft goals. Low, medium, and high close about one third, two thirds, and all of the gap from that term's usual load down to the full-time minimum, so the three strengths land on different loads. On-time graduation stays ahead of those goals unless the student explicitly accepts a later finish. See `SOLVER_README.md`.

## Datasets

`PLANNER_DATASET=mock` (the default) keeps the original credit-hour catalog, majors, and offerings. `PLANNER_DATASET=cmu` loads `data/cmu/` and plans in **units**:

- courses and and/or prerequisite trees from `data/cmu/cmu_courses.json`
- B.S. Artificial Intelligence, Computer Science, Statistics and Machine Learning, and Information Systems from `data/cmu/cmu_majors.json`
- which semesters a course runs, from `data/offerings_cmu.html` (codes like `15122` are normalized to `15-122`)

Open-ended rules (SCS humanities and arts, science and engineering, "any 200-level SCS course") are unit budgets filled with `ELECTIVE` placeholders, with the original wording kept in `planner_notes`. Workload caps are environment variables; the defaults and their catalog sources are in `config.py` and `data/cmu/README.md`.

## Replacing the demo data

Only `data_access.py` touches runtime university data. Student transcript exports are read from `data/banner_<username>.csv`; each file must use the exact header and column order in `data/banner_shacrse_student_export.csv`. The course identity is `SHACRSE_SUBJ_CODE` followed by `SHACRSE_CRSE_NUMB`. `SHACRSE_CRN` is section-specific metadata and is not used as a course code. Term suffixes `10`, `50`, and `80` map to Spring, Summer, and Fall, respectively; `000000` is reserved for AP exam credit. Grade codes `T` and `P` map to AP and transfer source labels. Keep the report indicator as export metadata; it does not affect completion rules. SQLite continues to hold student and advisor accounts, not transcript rows. The checked-in `banner_shacrse_student_export.csv` is an unassigned example; the demo uses one named CSV per login. Swap data-access functions for your student information system, catalog API, and schedule of classes; the rest of the app depends only on the shapes they return. The offerings parser expects a table with `Course`, `Title`, and, for each of `Fall`, `Spring`, and `Summer`, an offered mark plus `Days`, `Start`, and `End` columns. For example:

| Course | Fall | Fall Days | Fall Start | Fall End |
|---|---|---|---|---|
| CS101 | ✓ | Mon, Wed | 09:00 | 09:50 |
| MATH101 | ✓ | Wed, Fri | 09:30 | 10:20 |

Weekdays are comma-separated abbreviations (`Mon` through `Sun`) and times use 24-hour `HH:MM`. An overlapping day and time in the same term is rejected (the sample CS101 and MATH101 meetings conflict on Wednesday). Meetings that only touch at an endpoint, such as 09:00–09:50 followed by 09:50–10:40, are allowed. Each term has its own schedule; the demo repeats the schedule each academic year.

## Before real students use it

- **Administrative reset.** Stop the Flask process, then run `python reset_service.py --dry-run --all` to inspect the impact. Use `python reset_service.py --all --yes --confirm-service-stopped` for a full generated-state reset, or select `--students` / `--advisors` with comma-separated IDs or usernames. Student selection deletes that student's whole tentative-plan row. Advisor selection preserves plans while clearing only that advisor's review status, reason, timestamp, and ID. Student/advisor account credentials, transcripts, and catalog data remain unchanged. Set `PLANNER_RESET_BACKUP_ROOT` and an `os.pathsep`-separated `PLANNER_RESET_BACKUP_PATHS` to allow explicit backup/snapshot cleanup; targets outside the configured root are refused. Every real reset securely deletes from SQLite, checkpoints/truncates WAL, vacuums, rotates the local session token, and requires a service restart. External AI-provider retention and filesystem snapshots remain outside this command unless separately configured.
- Replace the username/password page with campus SSO (SAML/OIDC); add rate limiting and HTTPS.
- Transcripts are sent to the OpenAI API during planning. Review FERPA obligations and your data-processing agreement first.
- Real catalogs need more rules than this prototype models: corequisites, minimum GPA, course-by-year offering patterns beyond the offerings snapshot, transfer-equivalency, and double-counting policies. The CMU dataset does model and/or prerequisite trees; the mock catalog still uses flat AND lists.
- Keep an advisor in the loop; plans are labeled as a planning aid.
