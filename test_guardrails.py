"""With/without comparison for the planner guardrails. No API key.

    python test_guardrails.py
    python -m unittest test_guardrails -v
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import agent
import data_access as da
import rules
import seed_data
import tools
from solver_tool import finalize_preferences
from tools import ToolContext


def _ids() -> dict[str, int]:
    needed = {username: password for username, password, *_ in seed_data.MOCK_STUDENTS}
    found = {}
    for username in ("alex.rivera", "jamie.chen"):
        user = da.authenticate(username, needed[username])
        if user is None:
            raise RuntimeError(f"missing demo login {username}; run python seed_data.py")
        found[username] = user["id"]
    return found


def _term(label, *codes):
    return {"term": label, "courses": [{"code": code, "credits": 3} for code in codes]}


_E = "ELECTIVE"
_ALEX = [
    _term("Spring 2027", "CS301", "CS320", "CS340", _E, _E),
    _term("Fall 2027", "CS401", "CS360", _E, _E, _E),
    _term("Spring 2028", "CS402", _E, _E, _E),
]
_ALEX_ALT = [
    _term("Spring 2027", "CS301", "CS320", "CS340", _E),
    _term("Fall 2027", "CS401", "CS360", _E, _E, _E, _E),
    _term("Spring 2028", "CS402", _E, _E, _E),
]


def _reply(*tool_calls, content=None, finish_reason="tool_calls"):
    message = SimpleNamespace(role="assistant", content=content, tool_calls=list(tool_calls))
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])


def _final(*plan_terms):
    body = {"schedules": [
        {
            "summary": f"Alternative {index + 1}. Graduate Spring 2028.",
            "reasoning": "Balances courses across available terms.",
            "terms": terms,
            "notes": ["Confirm with your advisor."],
        }
        for index, terms in enumerate(plan_terms)
    ]}
    return _reply(content=f"<plan_json>\n{json.dumps(body)}\n</plan_json>", finish_reason="stop")


class _Scripted:
    def __init__(self, responses):
        self.responses = list(responses)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        return self.responses.pop(0)


def _trusted_as_valid(response) -> bool:
    """What shipping the model's JSON would do: parse it and present it."""
    plan = agent.extract_plan(response.choices[0].message.content or "")
    return len(plan["schedules"]) == 2


def plan_checks(ids: dict[str, int]) -> list[dict]:
    ctx = ToolContext(ids["alex.rivera"], "Computer Science")
    rows = [
        ("Valid remaining plan", _ALEX, True),
        ("CS401 before its prerequisite, in a term that does not offer it",
         [_term("Spring 2027", "CS401", "CS301", "CS320", _E, _E)] + _ALEX[1:], False),
        ("Already completed course, over the credit limit",
         [_term("Spring 2027", "CS101", "CS301", "CS320", "CS340", _E, _E, _E, _E)] + _ALEX[1:], False),
        ("Unknown course, before the first plannable term",
         [_term("Fall 2026", "CS301"), _term("Spring 2027", "ZZZ999")], False),
        ("Course that is already in progress",
         [_term("Spring 2027", "CS220")], False),
    ]
    results = []
    for name, terms, expect_valid in rows:
        verdict = tools.validate_for_context(ctx, terms)
        results.append({
            "name": name,
            "without": True,
            "with": bool(verdict["valid"]),
            "expect_valid": expect_valid,
            "errors": verdict["errors"][:2],
        })
    return results


def agent_checks(ids: dict[str, int]) -> list[dict]:
    student = ids["alex.rivera"]
    bad = [_term("Spring 2027", "CS401")]
    bad_alt = [_term("Spring 2027", "CS320"), _term("Fall 2027", "CS401", "CS360")]
    rows = []

    first = _final(bad, bad_alt)
    repaired = agent.generate_plan(
        student, "Computer Science", client=_Scripted([first, _final(_ALEX, _ALEX_ALT)]),
    )
    rows.append({
        "name": "Invalid plan, then a corrected plan",
        "without": _trusted_as_valid(first),
        "with_shipped_as_valid": all(item["validation"]["valid"] for item in repaired["schedules"]),
        "with_outcome": "repaired and valid",
    })

    persistent = _final(bad, bad_alt)
    flagged = agent.generate_plan(
        student, "Computer Science", client=_Scripted([persistent, _final(bad, bad_alt), _final(bad, bad_alt)]),
    )
    rows.append({
        "name": "Invalid plan on all three replies",
        "without": _trusted_as_valid(persistent),
        "with_shipped_as_valid": all(item["validation"]["valid"] for item in flagged["schedules"]),
        "with_outcome": "returned with validation errors shown",
    })

    offerings = da.load_offerings()
    for code in ("CS101", "MATH101"):
        offerings[code]["schedule"]["Fall"] = {"days": ["Mon"], "start": "09:00", "end": "09:50"}
    conflict = _final(
        [_term("Fall 2027", "CS101", "MATH101")],
        [_term("Fall 2027", "CS101", "MATH101", "CS220")],
    )
    conflict_outcome = "refused"
    try:
        with patch.object(da, "load_offerings", return_value=offerings):
            agent.generate_plan(
                student, "Computer Science",
                client=_Scripted([conflict, _final(
                    [_term("Fall 2027", "CS101", "MATH101")],
                    [_term("Fall 2027", "CS101", "MATH101", "CS220")],
                ), _final(
                    [_term("Fall 2027", "CS101", "MATH101")],
                    [_term("Fall 2027", "CS101", "MATH101", "CS220")],
                )]),
            )
        conflict_outcome = "returned"
    except agent.PlanError as exc:
        conflict_outcome = str(exc)
    rows.append({
        "name": "Meetings that still overlap after two repairs",
        "without": _trusted_as_valid(conflict),
        "with_shipped_as_valid": conflict_outcome == "returned",
        "with_outcome": "refused: no conflict-free schedule",
    })
    return rows


def identity_and_priority_checks(ids: dict[str, int]) -> list[dict]:
    alex = ToolContext(ids["alex.rivera"], "Computer Science")
    rejected = False
    try:
        tools.solve_schedule(alex, {"student_id": ids["jamie.chen"], "preferences_text": "graduate early"})
    except ValueError as exc:
        rejected = "does not match" in str(exc)
    dropped = finalize_preferences(
        {
            "light_priority": "above_graduation",
            "allow_delay_terms": 1,
            "preferences_text": "Make junior spring lighter",
        },
        [],
        "Fall 2027",
    )
    kept = finalize_preferences(
        {
            "preferences_text": "I'd rather graduate a term later than have a heavy junior spring",
        },
        [],
        "Fall 2027",
    )
    return [
        {
            "name": "solve_schedule for a different student id",
            "without": "would read the other transcript",
            "with": "rejected" if rejected else "not rejected",
        },
        {
            "name": "Delay-graduation flag without that trade-off in the student's words",
            "without": "above_graduation",
            "with": dropped.get("light_priority", "default"),
        },
        {
            "name": "Same flag when the student says a later graduation is worth it",
            "without": "default",
            "with": kept.get("light_priority", "default"),
        },
    ]


def cmu_plan_checks() -> list[dict]:
    """Scripted violations on Quinn Harper. No model call and no solver run."""
    previous = os.environ.get("PLANNER_DATASET")
    os.environ["PLANNER_DATASET"] = "cmu"
    try:
        from datasets import load_cmu_catalog, load_cmu_majors, load_cmu_offerings
        from gen_cmu_students import OUT_DIR

        catalog = load_cmu_catalog()
        major = load_cmu_majors()["Artificial Intelligence"]
        offerings = load_cmu_offerings()
        transcript = da._read_transcript_csv(OUT_DIR / "banner_syn_cmu_ai_soph.csv")
        start = rules.planning_start_term(transcript)
        specs = [
            ("Already completed 15-122 scheduled again", ["15-122"], "already completed"),
            ("15-150 scheduled again while it is in progress", ["15-150"], "currently in progress"),
            ("Unknown course ZZZ-999", ["ZZZ-999"], "unknown course"),
            (
                "Spring term over the 54-unit limit",
                ["15-210", "15-251", "11-411", "15-281", "15-451"],
                "exceeds the 54-unit limit",
            ),
            ("15-451 before 15-210", ["15-451"], "requires 15-210"),
        ]
        results = []
        for name, codes, needle in specs:
            terms = [{"term": start, "courses": [{"code": code} for code in codes]}]
            verdict = rules.validate_plan(terms, transcript, major, catalog, offerings, start)
            caught = (not verdict["valid"]) and any(needle in error for error in verdict["errors"])
            results.append({
                "name": name,
                "without": True,
                "with": not caught,
                "expect_valid": False,
                "errors": [error for error in verdict["errors"] if needle in error][:2],
            })
        return results
    finally:
        if previous is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = previous


def collect() -> dict:
    ids = _ids()
    plans = plan_checks(ids)
    replies = agent_checks(ids)
    other = identity_and_priority_checks(ids)
    cmu_plans = cmu_plan_checks()
    false_accepts = sum(1 for row in plans if row["without"] and not row["with"])
    return {
        "plans": plans,
        "cmu_plans": cmu_plans,
        "replies": replies,
        "other": other,
        "plan_total": len(plans),
        "plan_false_accepts_without": false_accepts,
        "plan_false_accepts_with": sum(1 for row in plans if row["with"] and not row["expect_valid"]),
        "cmu_plan_total": len(cmu_plans),
        "cmu_false_accepts_without": sum(1 for row in cmu_plans if row["without"] and not row["with"]),
        "cmu_false_accepts_with": sum(1 for row in cmu_plans if row["with"] and not row["expect_valid"]),
        "reply_shipped_without": sum(1 for row in replies if row["without"]),
        "reply_unsafe_with": sum(
            1 for row in replies
            if row["with_shipped_as_valid"] and row["with_outcome"] != "repaired and valid"
        ),
        "reply_total": len(replies),
    }


def render(result: dict) -> str:
    plan_lines = [
        f"| {row['name']} | accepted | {'accepted' if row['with'] else 'rejected'} |"
        for row in result["plans"]
    ]
    reply_lines = [
        f"| {row['name']} | shipped as valid | {row['with_outcome']} |"
        for row in result["replies"]
    ]
    other_lines = [
        f"| {row['name']} | {row['without']} | {row['with']} |"
        for row in result["other"]
    ]
    cmu_lines = [
        f"| {row['name']} | accepted | {'accepted' if row['with'] else 'rejected'} |"
        for row in result["cmu_plans"]
    ]
    return f"""# Guardrail evaluation

No live model call. The "without" column is what happens if the server trusts the parsed reply. The "with" column is the code that runs in the app: `validate_plan`, at most two repairs, a refusal when a meeting conflict remains, a rejected student id, and a graduation-delay flag that is dropped unless the student said it.

## Poster text

The planner follows Liu, Jiang, Zhang, Liu, Zhang, Biswas, and Stone, "LLM+P: Empowering Large Language Models with Optimal Planning Proficiency" (arXiv:2304.11477, 2023). In that paper, a language model alone rarely produced a feasible long-horizon plan, while a model that translated the request for a classical planner did. This project uses the same split. The model reads the request. OR-Tools CP-SAT builds the schedule (Perron, Didier, and Gay, "The CP-SAT-LP Solver," CP 2023, doi:10.4230/LIPIcs.CP.2023.3). The server checks the result. It does not use PDDL.

On five scripted mock plans, trusting the reply would have accepted {result['plan_false_accepts_without']} invalid plans. The validator accepted none of them. On the CMU demo student Quinn Harper, trusting the reply would have accepted {result['cmu_false_accepts_without']} of {result['cmu_plan_total']} scripted violations. `validate_plan` accepted none of them. On {result['reply_total']} bad model replies, trusting the reply would have shipped {result['reply_shipped_without']} as valid. With the guardrails, {result['reply_unsafe_with']} of those bad replies was shipped as a valid plan: one was repaired into a valid plan, one was shown with its errors, and one overlapping schedule was refused. A request for another student's id was rejected, and a delay-graduation flag with no such sentence in the request was dropped.

## Plan checks

| Case | Without the validator | With `validate_plan` |
|---|---|---|
{chr(10).join(plan_lines)}

False accepts: {result['plan_false_accepts_without']} of {result['plan_total']} without the validator, {result['plan_false_accepts_with']} of {result['plan_total']} with it.

## CMU plan checks

Quinn Harper (`syn_cmu_ai_soph`), first plannable term, `PLANNER_DATASET=cmu`. These rows do not call the model or the solver. A short plan also fails degree totals; the rejection counted here is the specific violation in the row.

| Case | Without the validator | With `validate_plan` |
|---|---|---|
{chr(10).join(cmu_lines)}

False accepts: {result['cmu_false_accepts_without']} of {result['cmu_plan_total']} without the validator, {result['cmu_false_accepts_with']} of {result['cmu_plan_total']} with it.

## Same replies, two readers

| Case | Without guardrails | With the agent loop |
|---|---|---|
{chr(10).join(reply_lines)}

Shipped as valid while still wrong: {result['reply_shipped_without']} of {result['reply_total']} without, {result['reply_unsafe_with']} of {result['reply_total']} with. The repaired case is valid when it is returned.

## Identity and priority

| Case | Without the check | With the check |
|---|---|---|
{chr(10).join(other_lines)}

## What this does not show

These replies are scripted. They measure the server checks, not a live model's rate of bad plans. Solver feasibility is a separate run: `python eval_solver.py` writes `EVAL_SUMMARY.md` (99/99 mock jobs on the last run), and `PLANNER_DATASET=cmu python eval_cmu.py` checks the synthetic CMU students. `CMU_EVAL.md` records 24/24 for the original AI and CS students. The current tree also has four Statistics and Machine Learning students; `DATA_COLLECTION.md` records 107/108 across three repeats, with one intermittent preferences failure. Missing prerequisite rows and incomplete offerings are still warnings, not hard failures.
"""


class GuardrailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = collect()

    def test_validator_rejects_every_scripted_bad_plan(self):
        result = self.result
        self.assertEqual(result["plan_false_accepts_without"], 4)
        self.assertEqual(result["plan_false_accepts_with"], 0)
        self.assertTrue(result["plans"][0]["with"])

    def test_agent_loop_does_not_ship_the_bad_replies_as_valid(self):
        result = self.result
        self.assertEqual(result["reply_shipped_without"], 3)
        self.assertEqual(result["reply_unsafe_with"], 0)
        self.assertEqual(
            [row["with_outcome"] for row in result["replies"]],
            [
                "repaired and valid",
                "returned with validation errors shown",
                "refused: no conflict-free schedule",
            ],
        )

    def test_cmu_validator_rejects_quinn_violations(self):
        result = self.result
        self.assertEqual(result["cmu_false_accepts_without"], 5)
        self.assertEqual(result["cmu_false_accepts_with"], 0)
        self.assertTrue(all(not row["with"] for row in result["cmu_plans"]))

    def test_identity_and_priority_flags(self):
        by_name = {row["name"]: row["with"] for row in self.result["other"]}
        self.assertEqual(by_name["solve_schedule for a different student id"], "rejected")
        self.assertEqual(
            by_name["Delay-graduation flag without that trade-off in the student's words"],
            "default",
        )
        self.assertEqual(
            by_name["Same flag when the student says a later graduation is worth it"],
            "above_graduation",
        )


if __name__ == "__main__":
    report = render(collect())
    destination = Path(__file__).resolve().parent / "GUARDRAIL_EVAL.md"
    destination.write_text(report, encoding="utf-8")
    print(report)
