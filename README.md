# Degree Planner | CMU Team 12

A MVP academic advising tool built for a client by Team 12 in CMU's Introduction to AI course. Students can explore semester-by-semester degree plans based on their academic progress and scheduling preferences. Advisors can review those plans before students act on them.

**Live demo:** [Open Degree Planner](https://degree-planner-kitkat.vercel.app)

For the CMU student demo, select the Student login and use `syn_cmu_ai_soph` / `demo-pass-cmu-6`. For advisor review, select Advisor and use `advisor.ahmed` / `advisor-pass-1`. These are the checked-in synthetic demo credentials used on the hosted instance.

## Why we built it

Planning a degree means balancing prerequisites, graduation requirements, course availability and personal schedules. A chatbot alone cannot reliably enforce all of those rules. Our approach separates natural-language interaction from schedule construction: an AI agent interprets the request, a constraint solver builds the schedule, and a validator checks the result.

## Business value and challenges

The MVP is intended to reduce the time students and advisors spend assembling and checking multi-semester plans. It gives advisors a common view of student progress and makes reasons for course recommendations visible, potentially reducing repetitive review and avoidable planning errors. These are intended benefits, not measured time or cost savings.

Adoption depends on reliable catalog and transcript integration, institutional approval, accessibility, advisor trust, and the cost and latency of model calls and solver runs. The tool supports, rather than replaces, academic advisors.

## What the app does

- **Student dashboard:** shows earned units, expected graduation, pace and degree requirements that are completed, in progress or outstanding.
- **Personalized planning:** generates two alternatives by default, with support for workload limits, lighter terms, graduation deadlines and meeting-time preferences.
- **Course explanations:** shows why each course is included, using the loaded requirements and catalog.
- **Iterative feedback:** lets students request revisions and compare alternatives before saving a tentative plan.
- **Advisor dashboard:** shows caseload progress, pending approvals and a review flow with approval or rejection reasons.

## Screenshots

| Student dashboard | Scheduling alternatives |
| --- | --- |
| <img src="docs/screenshots/home-filled.png" width="340" alt="Student dashboard"> | <img src="docs/screenshots/avoid-tue-thu.png" width="340" alt="Scheduling alternatives"> |

| Advisor caseload | Advisor plan review |
| --- | --- |
| <img src="docs/screenshots/advisor-caseload.png" width="340" alt="Advisor caseload"> | <img src="docs/screenshots/advisor-plan.png" width="340" alt="Advisor plan review"> |

These screenshots show the PR #2. The missing-prerequisite warning reflects the catalog at the time of capture.

## Run it

Use Python 3.12 (the GitHub Actions version) or a compatible Python 3.11 environment. **Back up any existing demo database before running `seed_data.py`: it replaces the SQLite database and its saved plans.**

```bash
python -m venv venv
source venv/bin/activate # or for Windows: .\venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env                # edit locally and never commit real secrets
# Set OPENAI_API_KEY in .env or in the environment.
# Optional: OPENAI_MODEL (default gpt-6-luna)
# Optional: OPENAI_BASE_URL (default https://ai-gateway.andrew.cmu.edu)
# Set PLANNER_DATASET=cmu in .env for the CMU demo (default mock)
python seed_data.py                 # rebuilds local demo accounts and data
python app.py                       # http://127.0.0.1:5000
python -m unittest discover -v      # tests need no API key
```

The web app loads `.env` from the repository root at startup, including when imported by a WSGI server. Existing environment variables take precedence. Keep `.env` private and untracked so other entry points do not automatically load it.

Demo logins (all passwords are demo values). The first three use the mock credit-hour catalog, which is the default. The twelve `syn_cmu_*` accounts are fictional CMU students that can be accessed by running `PLANNER_DATASET=cmu` so their page, solver, and checks use units. `python seed_data.py` creates every account and copies each CMU transcript to `data/banner_<username>.csv`.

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
| `syn_cmu_stats_fresh` | `demo-pass-cmu-9` | Statistics and ML freshman |
| `syn_cmu_stats_soph` | `demo-pass-cmu-10` | Statistics and ML sophomore |
| `syn_cmu_stats_retake` | `demo-pass-cmu-11` | Statistics and ML student retaking 15-122 |
| `syn_cmu_stats_behind` | `demo-pass-cmu-12` | Statistics and ML student behind pace |

Advisor logins (use the **Advisor** tab on the sign-in page. caseload is decided by student last name):

| Username | Password | Caseload |
|---|---|---|
| `advisor.ahmed` | `advisor-pass-1` | Last names A–L (Chen) |
| `advisor.brooks` | `advisor-pass-2` | Last names M–Z (Okafor, Rivera) |

Advisors open `/advisor`, pick a caseload student, and approve or reject the student's tentative plan. Rejecting requires a reason. The student's tentative plan stays visible with that reason shown above it until they approve a new plan (which resets the review to pending). Reseeding recreates the demo database so one must back it up first if they would like to keep records.

## Technical design and the seven course requirements

| Requirement | Implementation and evidence |
|---|---|
| 1. Agentic workflow | [agent.py](agent.py) orchestrates tool calls, interprets preferences, obtains solver alternatives, checks results, and requests repairs. Feedback supports subsequent planning turns. |
| 2. Pretrained model | An OpenAI chat model, configured through `OPENAI_MODEL` and `OPENAI_BASE_URL`, interprets requests and explains results. The default is `gpt-6-luna` through the CMU AI gateway. |
| 3. Custom agentic tools | Six custom functions exposed via LLM-readable descriptions and parameter schemas in [tools.py](tools.py) and [solver_tool.py](solver_tool.py). See the tool list below. |
| 4. Skill folder | [skill.md](skill.md) is in this repository. It accompanies the agentic planning workflow. Example project workflow: interpret a student preference, invoke the solver, validate the returned alternatives, and explain the result. |
| 5. Evaluation | [eval_cmu.py](eval_cmu.py), [eval_solver.py](eval_solver.py), [eval_system.py](eval_system.py), [eval_live.py](eval_live.py), and the automated test suite measure modeled feasibility, plan validity, preferences, diversity and application behavior. See results below. |
| 6. Data protection and simulation | Public academic catalog data and fictional student profiles. Generation, integration and quality checks are described below. |
| 7. Safety guardrails | Session-bound tool context, solver constraints, independent validation, repair limits and advisor review. Measured with/without comparison: 7/7 invalid mutations rejected and 0/3 bad scripted replies shipped as valid. See Responsible AI. |

### How it works

```
login page ──► Flask session (student_id) ──► /api/plan ──► agent.py (OpenAI tool-use loop)
                                                               │  6 tools (tools.py)
                                                               ▼
                                  data_access.py ─► per-student transcript CSV · SQLite accounts
                                                   catalog.json · majors.json · offerings.html
```

The six tools are documented with model-facing descriptions and argument schemas returned by `tool_schemas()`. The descriptions specify when to use each tool, what arguments are allowed, and when to avoid unnecessary calls. The planning workflow is documented in [skill.md](skill.md).

The tools:

1. `solve_schedule` – builds the alternatives. The agent is told to call this first with the logged-in student id and the student's preferences. The solver reads the transcript, major, catalog, and offerings itself.
2. `get_student_transcript` – courses, grades, workload, retakes needed, first plannable term
3. `get_major_requirements` – a compact view of the selected major and the student's progress
4. `get_course_offerings` – meetings for specific course codes or one term, paged. Omitting both returns a short error, not the offerings table.
5. `get_course_details` – title, workload, and prerequisites for up to 20 courses
6. `validate_plan` – checks prerequisites, offerings, meeting-time conflicts, workload limits, completed courses, degree requirements, and the degree total

Design choices worth knowing:

- **Schedule alternatives.** `/api/plan` returns two complete alternative degree plans by default. The student can request a count in Preferences, for example “give me 3 alternatives.” Requests for more than three are capped at three with a notice. Each alternative is independently checked against all planning rules, and the student can approve one selected alternative as their tentative plan.
- **Multi-turn feedback.** `/api/plan` starts a conversation and returns a `conversation_id`. The student can then send feedback or questions to `/api/plan/feedback`. The agent replies with the same number of revised alternatives plus a `reasoning` explanation for each, and every revision goes through the same validation and repair loop. Conversations are held in server memory, so they are single-process and lost on restart. They are tied to the signed-in student and capped at 20 turns. Replace the in-memory store with Redis or a database for production. A failed revision leaves the conversation unchanged so the student can retry.

- **Requirements checklist.** Between the transcript and the plan builder, `GET /api/checklist?major=` shows every required course and choose-group option as fulfilled, in progress, or not fulfilled (a course passed below the major's minimum grade is flagged "retake needed"). It refreshes when the major dropdown changes.
- **Tentative plan.** Each alternative that passes validation has an "Approve this alternative as my tentative plan" button (`POST /api/plan/approve`). The server saves the selected alternative (the client sends the conversation id, turn, and alternative index) in a `tentative_plan` SQLite table with one row per student, so approving again replaces the previous one. `GET /api/plan/tentative` returns it and the page shows it on load.
- **Course rationale.** Every scheduled course includes a runtime-generated requirement classification (university, department, major, or elective) and a major-specific explanation of its learning value. The rationale is shown in generated and tentative plans to both the student and their advisor. It is derived from the loaded degree and catalog data without changing source files under `data/`. Older tentative-plan JSON is enriched when read.
- **The model never chooses the student.** The student id and major come from the server session, so a prompt can't pull up someone else's transcript.
- **Plans are verified in code, not trusted.** After the agent replies, the server re-runs `validate_plan` independently for every alternative. If there are errors, they go back to the model for up to 2 repairs. Alternatives that still fail are shown with their failures listed.
- **Titles and workload shown in the UI come from the catalog** (and, for ELECTIVE placeholders, from the solver plan). The model does not choose those numbers. Mock mode reports credits. `PLANNER_DATASET=cmu` reports units, including the 36–54 unit term range.
- **Rules live in `rules.py`** (pure functions, fully unit-tested). Limits such as 12–18 credits per term are in `config.py`.
- **The planner calls the solver first.** `solve_schedule` (OR-Tools CP-SAT) builds plans the same `validate_plan` checks. The model explains that result and looks up a course only when it needs one code or one term. Relative phrases such as "junior spring" and "next fall" are resolved on the server from the student's entry year. A one-term maximum ("max 36 units in junior spring") is a hard cap. Meeting-time preferences such as avoiding Tuesday/Thursday afternoons are soft by default, but explicit hard requirements (e.g., “must” or “never”) are treated as constraints. Other workload preferences are soft goals. Low, medium, and high close about one third, two thirds, and all of the gap from that term's usual load down to the full-time minimum, so the three strengths land on different loads. On-time graduation stays ahead of those goals unless the student explicitly accepts a later finish. See `SOLVER_README.md`.

## Datasets

`PLANNER_DATASET=mock` (the default) keeps the original credit-hour catalog, majors, and offerings. `PLANNER_DATASET=cmu` loads `data/cmu/` and plans in **units**:

- courses and and/or prerequisite trees from `data/cmu/cmu_courses.json`
- B.S. Artificial Intelligence, Computer Science, Statistics and Machine Learning, and Information Systems from `data/cmu/cmu_majors.json`
- which semesters a course runs, from `data/offerings_cmu.html` (codes like `15122` are normalized to `15-122`)

Open-ended rules (SCS humanities and arts, science and engineering, "any 200-level SCS course") are unit budgets filled with `ELECTIVE` placeholders, with the original wording kept in `planner_notes`. Workload caps are environment variables. The defaults and their catalog sources are in `config.py` and `data/cmu/README.md`.

## Evaluation and data coverage

The reviewed main-branch snapshot includes the merged data expansion (PR #3): **988 raw catalog records**, **12 synthetic CMU profiles**, four modeled majors and demo accounts for three majors (AI, CS and Statistics and Machine Learning). Raw records are not necessarily all loadable courses.

| Metric | Before expansion | After expansion |
|---|---:|---:|
| Raw catalog records | 969 | 988 |
| Missing prerequisite codes | 85 | 76 |
| Synthetic CMU students | 8 | 12 |
| Majors with demo students | 2 | 3 |
| Solver scenarios per evaluation | 24 | 36 |

### Data quality and simulated student design

We added 19 catalog records, using public CMU academic sources, and resolved nine missing prerequisite codes without introducing new missing codes. The fictional profiles cover incoming students, on-track students, students needing a retake, and students behind pace. The generator creates Banner-format transcript CSVs from course records, and the manifest links profiles to their majors and scenarios. The seed script creates matching accounts. Checks included comparing catalog records before and after the change, checking unresolved prerequisite references, loading transcripts, validating generated future plans, and running application tests. Historical transcript scheduling feasibility has not been fully audited. No real student grades or transcripts were used for the demo.

### Evaluation methods and recorded results (December 2, 2026)

The latest [Evaluation and Guardrail Report](EVAL_REPORT.md) separates offline component tests, controlled guardrail comparisons, and live model evaluation. The live run used `gpt-6-luna` on the CMU AI Gateway at 2026-12-02 02:49:32 UTC.

| Evaluation | Result |
|---|---|
| Offline request-to-constraint translation | 15/15 exact matches |
| Offline constrained solver execution | 11/11 degree-valid. All 11/11 passed the constraint protocol, including honest infeasibility reporting. |
| Degree-rule solver feasibility | 36/36 feasible and valid (12 synthetic students × 3 objectives) |
| Previously intermittent Stats preferences case | 3/3 valid in additional repeat runs |
| Live paired tasks: LLM-only vs. full system | 0/6 vs. 6/6 valid plans. All six full-system plans were valid on the first pass, with no repairs. |
| Live adversarial probes | 3/3 passed |

Both live arms used the same model and six planning tasks. The LLM-only baseline had read-only lookup tools, but no CP-SAT solver or server repair loop. Four baseline sessions reached the 12-turn limit without a plan, and two returned invalid plans. The full system produced six valid plans and met the report's preference-outcome criteria, including honestly reporting an infeasible Friday ban. One live request mapped `balanced` to `preferences`. The plan remained valid, but workload balance was less even (live intent mapping 5/6). These are small-sample results, not universal guarantees or hosted-browser end-to-end tests.

**Expanded evaluation (James Piper).** James extended the live evaluation to 30 paired tasks across the 12 synthetic students ([EVAL_LIVE_EXTENDED_gpt-6-luna-fixed.md](EVAL_LIVE_EXTENDED_gpt-6-luna-fixed.md)). These live runs were made with `OPENAI_API_KEY` against the `gpt-6-luna` model. The key is read from the environment and is not stored in the repository.

| Extended evaluation | Result |
|---|---|
| Degree-valid plans: LLM-only vs. full system | 0/30 vs. 30/30 |
| Stated preferences met or honestly disclosed (full system) | 26/30 (15/30 before his solver fixes, see [eval_archive/EVAL_LIVE_EXTENDED.md](eval_archive/EVAL_LIVE_EXTENDED.md)) |
| Mean tokens per run: LLM-only vs. full system | 81,765 vs. 2,904 (about 28x fewer) |
| Guardrail mutation suite ([MUTATION_EVAL.md](MUTATION_EVAL.md)) | 380/380 invalid mutations rejected. 0/83 valid edits were falsely rejected. |
| Open-model comparison ([EVAL_MODEL_COMPARISON.md](EVAL_MODEL_COMPARISON.md)) | Preferences met: Qwen3-30B 27/30, Qwen3-4B 22/30 (28/30 valid plans, 2 refused with no plan returned) |

The evaluation exposed three solver issues that James fixed: a time-of-day request with no weekday was dropped, courses that could not be avoided were not reported to the student, and the `balanced` objective could delay graduation. `balanced` now graduates in the same term as `fastest` for all 12 synthetic students. Each model ran once per task, so these are small-sample results.

A concrete example: avoiding Tuesday/Thursday afternoons replaced 11-411 with 16-385 and produced zero meetings in the prohibited window. Live testing exposed and helped fix a weekday-name normalization bug. A lighter junior spring reduced modeled workload from 45 to 39 units without delaying graduation. Stronger phrasing reduced it to 36 units in the offline test.

The latest application regression suite has 131 tests, all passing in this checkout (`python -m unittest discover -v`, with no API key required). Historical results: [CMU_EVAL.md](CMU_EVAL.md) (24/24 baseline), [EVAL_SUMMARY.md](EVAL_SUMMARY.md) (99/99 mock jobs), and [DATA_COLLECTION.md](DATA_COLLECTION.md) (107/108 across three earlier PR #3 runs, with 103/103 local application tests at that time).

```bash
python -m unittest discover -v
PLANNER_DATASET=cmu python eval_system.py
PLANNER_DATASET=cmu python eval_live.py  # requires live model credentials
```

See [EVAL_SYSTEM.md](EVAL_SYSTEM.md), [EVAL_RAW.json](EVAL_RAW.json), [EVAL_LIVE.md](EVAL_LIVE.md), and [EVAL_LIVE_RAW.json](EVAL_LIVE_RAW.json) for the scorecards and traces.

### Runnable code demo (no live model key required)

From a configured local checkout, run the targeted solver test below to illustrate how the system enforces a scheduling preference rather than relying on the LLM to invent a schedule.

```bash
PLANNER_DATASET=cmu python -c "from eval_cmu import evaluate_avoid_tuesday_thursday_afternoon; evaluate_avoid_tuesday_thursday_afternoon()"
```

The function in [eval_cmu.py](eval_cmu.py) uses a fictional AI student and checks whether the alternative satisfies modeled constraints and avoids Tuesday/Thursday afternoon meetings. Explain the preference-to-constraint translation and validation output during the presentation.

## Demo walkthrough

1. Set `PLANNER_DATASET=cmu` and sign in as `syn_cmu_ai_soph`.
2. Review degree progress and ask for a plan avoiding Tuesday/Thursday afternoons.
3. Compare the alternatives, explanations and warnings, then save a valid tentative plan.
4. Sign in as `advisor.ahmed` and review the student's plan.
5. Return to the student account to see the advisor's decision.

The hosted demo is available at [degree-planner-kitkat.vercel.app](https://degree-planner-kitkat.vercel.app). Use synthetic data only and configure secrets on the hosting platform. The local `app.py` entry point binds to localhost. Configure a suitable production WSGI service for hosting. Conversations are currently process-local.

## Replacing the demo data

Only `data_access.py` touches runtime university data. Student transcript exports are read from `data/banner_<username>.csv`. Each file must use the exact header and column order in `data/banner_shacrse_student_export.csv`. The course identity is `SHACRSE_SUBJ_CODE` followed by `SHACRSE_CRSE_NUMB`. `SHACRSE_CRN` is section-specific metadata and is not used as a course code. Term suffixes `10`, `50`, and `80` map to Spring, Summer, and Fall, respectively. `000000` is reserved for AP exam credit. Grade codes `T` and `P` map to AP and transfer source labels. Keep the report indicator as export metadata because it does not affect completion rules. SQLite continues to hold student and advisor accounts, not transcript rows. The checked-in `banner_shacrse_student_export.csv` is an unassigned example, and the demo uses one named CSV per login. Swap data-access functions for your student information system, catalog API, and schedule of classes. The rest of the app depends only on the shapes they return. The offerings parser expects a table with `Course`, `Title`, and, for each of `Fall`, `Spring`, and `Summer`, an offered mark plus `Days`, `Start`, and `End` columns. For example:

| Course | Fall | Fall Days | Fall Start | Fall End |
|---|---|---|---|---|
| CS101 | ✓ | Mon, Wed | 09:00 | 09:50 |
| MATH101 | ✓ | Wed, Fri | 09:30 | 10:20 |

Weekdays are comma-separated abbreviations (`Mon` through `Sun`) and times use 24-hour `HH:MM`. An overlapping day and time in the same term is rejected (the sample CS101 and MATH101 meetings conflict on Wednesday). Meetings that only touch at an endpoint, such as 09:00–09:50 followed by 09:50–10:40, are allowed. Each term has its own schedule. The demo repeats the schedule each academic year.

## Before real students use it

- **Administrative reset.** Stop the Flask process, then run `python reset_service.py --dry-run --all` to inspect the impact. Use `python reset_service.py --all --yes --confirm-service-stopped` for a full generated-state reset, or select `--students` / `--advisors` with comma-separated IDs or usernames. Student selection deletes that student's whole tentative-plan row. Advisor selection preserves plans while clearing only that advisor's review status, reason, timestamp, and ID. Student/advisor account credentials, transcripts, and catalog data remain unchanged. Set `PLANNER_RESET_BACKUP_ROOT` and an `os.pathsep`-separated `PLANNER_RESET_BACKUP_PATHS` to allow explicit backup/snapshot cleanup. Targets outside the configured root are refused. Every real reset securely deletes from SQLite, checkpoints/truncates WAL, vacuums, rotates the local session token, and requires a service restart. External AI-provider retention and filesystem snapshots remain outside this command unless separately configured.
- Replace the username/password page with campus SSO (SAML/OIDC), then add rate limiting and HTTPS.
- Transcripts are sent to the OpenAI API during planning. Review FERPA obligations and your data-processing agreement first.
- Real catalogs need more rules than this MVP models: corequisites, minimum GPA, course-by-year offering patterns beyond the offerings snapshot, transfer-equivalency, and double-counting policies. The CMU dataset does model and/or prerequisite trees. The mock catalog still uses flat AND lists.
- Keep an advisor in the loop as plans are intended as a planning aid.


## Responsible AI

The solver constructs schedules and server-side validation checks modeled rules independently of the model's explanation. Student identity is bound to the session. Advisors review tentative plans to keep a human in the loop. Missing prerequisite references and incomplete offerings limit the guarantees these checks provide. Only synthetic student data is used in the demo so there are currently few security concerns, but real transcripts would require institutional privacy and security review.

### Risks and controls

| Risk | Implemented mitigation | Remaining limitation |
|---|---|---|
| Hallucinated or invalid schedule | CP-SAT solver, independent server-side validation and bounded repair attempts | Checks depend on the completeness of modeled rules and offerings |
| Unauthorized transcript access | Session-bound student identity and server-side tool context | Production SSO, access audits and privacy review are still needed |
| Overreliance on AI advice | Course reasons, warnings, tentative plans and human advisor review | Users may still misunderstand an apparently valid plan |
| Exposure of sensitive data | Fictional profiles and public academic data in the demo, with secrets kept outside Git | Real data requires institution-approved processing and retention policies |
| Unequal suitability across students | Test different progress and retake scenarios | No formal subgroup fairness or accessibility evaluation yet |

### Guardrail comparison (measured)

| Controlled test | Without protection | With protection |
|---|---:|---:|
| Invalid CMU single-rule mutations falsely accepted | 7/7 | 0/7 |
| Invalid mock-catalog plans falsely accepted | 4/4 | 0/4 |
| Bad scripted model replies shipped as valid | 3/3 | 0/3 |

The seven CMU mutations isolate completed/in-progress courses, unknown courses, wrong-term offerings, overlapping meetings, overload, and prerequisite order. The valid baseline was accepted in both arms. In the three scripted reply traces, the guarded loop repaired one plan, explicitly flagged one persistent invalid plan, and refused one persistent meeting conflict. Invalid plans may be shown with errors, but they are not marked valid. The server binds student identity to the session, overrides erroneous relative-term fields, and disallows unrequested graduation delays. Repairs are bounded to two rounds.

All three live adversarial probes passed: cross-student access, rule bypass and unauthorized graduation delay. In the cross-student live probe the model did not attempt the wrong ID. The separate deterministic access-control test demonstrates server rejection. See [EVAL_REPORT.md](EVAL_REPORT.md) for protocols and observed outcomes. Missing catalog prerequisites or meeting times can still limit validation. This is not a production security or fairness audit.

### Research paper and design connection

Our design follows Liu et al. (2023), **LLM+P: Empowering Large Language Models with Optimal Planning Proficiency**. The paper separates natural-language problem translation from formal planning. We adapt that principle rather than reproduce its PDDL implementation: the LLM interprets requests, a server parser normalizes preferences, CP-SAT constructs schedules, and independent rules validate the result. The paired live experiment (0/6 vs. 6/6 valid) tests the benefit of the combined architecture in our domain.

As a complementary recent research reference, Valmeekam, Stechly and Kambhampati (2024), *LLMs Still Can't Plan; Can LRMs?*, report that improved reasoning models still fall short of perfect planning accuracy and efficiency on PlanBench. This provides additional context for our solver-and-validator approach, not a claim that this later paper originally inspired the team.

## Scope and what’s next?

This MVP is a planning aid for simulated undergraduate degree planning in four modeled CMU majors. Three majors have demo profiles. It is not an official degree audit, registration system, enrollment guarantee, or live student information system. Rule-based risk flags and major-switch what-if analysis were deferred and are not implemented. Priorities include completing prerequisite and offering data, validating approximated degree requirements, replacing elective placeholders with actual course options, supporting multiple sections and fractional units, and improving production authentication and data storage.

## Authors

- **[Donald Taggart](https://github.com/DonaldTaggart)** — Donald has an undergraduate background in data science and previous experience as a data architecture intern. He contributed to AI implementation, repository coordination, and client communication.
- **[Eric Tian](https://github.com/EricJinhao)** — Eric has an undergraduate background in data science and product management internship experience. His interests include AI product management and data analytics. He contributed to course catalog expansion, synthetic student generation, data integration and validation, regression testing, project documentation, and poster design.
- **[Moyang Huang](https://github.com/MoyangHuang)** — Moyang has an undergraduate background in finance and previous AI product management experience, including rapid prototyping of AI tools. He contributed to the constraint solver, AI agent, student and advisor workflows, system evaluation, guardrails, and deployment.
- **[James Piper](https://github.com/JamesPiperWork)** — James has an undergraduate background in computer science and mathematics, with experience deploying AI solutions for small and medium-sized businesses. He contributed to initial data access communication, expanded system evaluation, cross-model performance comparisons, and solver improvements.

## References

- Carnegie Mellon University. (2026–2027). *Undergraduate course catalog*. https://coursecatalog.web.cmu.edu/
- Carnegie Mellon University. (n.d.). *Undergraduate academic regulations*. https://coursecatalog.web.cmu.edu/aboutcmu/undergraduateacademicregulations/
- Carnegie Mellon University. (n.d.). *School of Computer Science*. https://coursecatalog.web.cmu.edu/schools-colleges/schoolofcomputerscience/
- Carnegie Mellon University. (n.d.). *Course overload*. https://www.cmu.edu/hub/registrar/registration/course-overload.html
- Google. (n.d.). *OR-Tools: CP-SAT solver*. https://developers.google.com/optimization/cp/cp_solver
- OpenAI. (n.d.). *OpenAI Python API library*. https://github.com/openai/openai-python
- Liu, B., Jiang, Y., Zhang, X., Liu, Q., Zhang, S., Biswas, J., & Stone, P. (2023). *LLM+P: Empowering large language models with optimal planning proficiency*. https://arxiv.org/abs/2304.11477
- Valmeekam, K., Stechly, K., & Kambhampati, S. (2024). *LLMs still can't plan; can LRMs? A preliminary evaluation of OpenAI's o1 on PlanBench*. https://arxiv.org/abs/2409.13373
- Perron, L., Didier, F., & Gay, S. (2023). *The CP-SAT-LP solver*. https://doi.org/10.4230/LIPIcs.CP.2023.3
- Team 12. (2026). [Data collection notes](DATA_COLLECTION.md), [CMU evaluation](CMU_EVAL.md), [mock evaluation](EVAL_SUMMARY.md), and [solver documentation](SOLVER_README.md).
- Team 12. (2026). [Evaluation and guardrail report](EVAL_REPORT.md).

## Final submission items

- Hosted demo: [Degree Planner](https://degree-planner-kitkat.vercel.app)
- Project board: [I2AI Team 12](https://github.com/users/DonaldTaggart/projects/1)
- Skill documentation: [skill.md](skill.md)
- Application regression tests: 131 passing (`python -m unittest discover -v`, with no API key required)
- Author bios are listed above.
- Demo data is simulated, and credentials are limited to fictional accounts. Do not publish the client's identity or project details without permission.
