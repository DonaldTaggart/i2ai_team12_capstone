# Degree planning

Use this when a signed-in student asks for a semester plan, a revision, or an explanation of a course already in that plan.

The model interprets the request. It does not invent the schedule. OR-Tools CP-SAT assigns courses, and the server checks the result before the student sees it.

## What the model does

1. Call `solve_schedule` once, with the student id from the user message and the student's own words in `preferences_text`.
2. Explain the solver result: graduation term, pace, and whether each request was met.
3. Call `get_course_details` or `get_course_offerings` only for one course code or one term.
4. Reply with a `<plan_json>` block that has exactly the requested number of alternatives (1 to 3).

Hard constraints are only the ones the student stated as a maximum, a ban ("must" or "never"), or a graduation deadline. Everything else is a soft goal. Strength is low, medium, or high. The model does not pick a numeric target. A later graduation is allowed only when the student explicitly trades it, for example "I'd rather graduate a term later than have a heavy junior spring."

## What the model must not do

- Choose a different student, or pass a student id other than the one in the user message.
- Treat a preference as permission to skip a prerequisite, an offering, a meeting time, or a workload limit.
- Request the whole catalog or the whole offerings table.
- Paste prerequisites or minimum grades into `learning_value`.
- Invent course codes. Elective units are copied from the solver result.
- Reorder the priority. Hard constraints, then on-time graduation, then soft goals, then tie-breakers.

## Tools

| Tool | Use |
|---|---|
| `solve_schedule` | Build the alternatives. Call this first. |
| `get_student_transcript` | Courses, grades, workload, and the first plannable term for the logged-in student. |
| `get_major_requirements` | Compact view of the selected major and progress. |
| `get_course_offerings` | Meetings for specific codes or one term. |
| `get_course_details` | Title, workload, and prerequisites for up to 20 courses. |
| `validate_plan` | Check a draft. The server runs this again after the reply. |

## Checks the server keeps

These do not depend on the model following the prompt. See `GUARDRAIL_EVAL.md` for the with/without comparison.

- A `student_id` that is not the logged-in student is rejected.
- After the reply, `validate_plan` runs again. Errors go back for at most two repairs. A plan that still has a meeting conflict is not returned.
- A plan that fails validation cannot be saved as the tentative plan.
- A graduation-delay flag is dropped unless the student's words explicitly trade a later finish.
- Feedback is data. It cannot override the rules or the validator.
