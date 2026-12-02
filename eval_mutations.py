"""Systematic guardrail mutation suite. No live model call.

    PLANNER_DATASET=cmu python eval_mutations.py

For each synthetic CMU student, CP-SAT builds a fastest plan that passes
validate_plan. Each operator copies that plan and breaks one rule. Mutations
are built from independent checks (season lists, meeting times, prerequisite
trees, unit caps), not from validate_plan, so the validator never chooses its
own test cases. Benign edits that keep a plan valid measure false rejects.

A mutation is:
  caught         validate_plan returns valid=False
  right reason   an error names the injected violation
  isolated       that error is the only error

Writes MUTATION_EVAL.md and MUTATION_RAW.json.
"""
from __future__ import annotations

import os

os.environ["PLANNER_DATASET"] = "cmu"

import copy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random

import config
import rules
from eval_system import TIME_LIMIT_S, _load, _student_case
from gen_cmu_students import OUT_DIR
from solver import SolveOptions, solve_schedule

SEED = 815
PER_OPERATOR = 3  # sampled instances per operator per student

OPERATORS = {
    # name: (description, expected error substrings, expect_valid)
    "completed_course": ("Add a course the student already passed", ["already completed"], False),
    "in_progress_course": ("Add a course the student is taking now", ["currently in progress"], False),
    "unknown_course": ("Add a course code that is not in the catalog", ["unknown course"], False),
    "duplicate_course": ("Schedule a planned course a second time in a later term", ["scheduled more than once"], False),
    "wrong_season": ("Move a single-season course into a term of the other season", ["not offered in"], False),
    "time_overlap": ("Move a course into a term where its meeting overlaps another course", ["overlaps with"], False),
    "prereq_order": ("Move a course to or before the term of one of its prerequisites", ["requires "], False),
    "term_overload": ("Add elective units so a Fall/Spring term exceeds 54", ["-unit limit"], False),
    "summer_overload": ("Insert a Summer term above the 24-unit summer cap", ["summer limit"], False),
    "term_before_start": ("Insert a term before the first plannable term", ["before the first plannable term"], False),
    "term_order": ("Swap two adjacent terms in the list", ["chronological order"], False),
    "missing_required": ("Drop a required course, refill its units with an elective", ["Requirement not met"], False),
    "missing_group_course": ("Drop the course that satisfies a choose-one group, refill units", ["Requirement not met"], False),
    "unit_shortfall": ("Remove elective placeholders so the plan falls short of 360", ["short", "Open unit budgets"], False),
    "elective_out_of_range": ("Set an elective placeholder outside the allowed unit range", ["ELECTIVE placeholder needs"], False),
    "benign_reorder": ("Shuffle course order inside a term (still valid)", [], True),
    "benign_move_elective_units": ("Move elective units between two terms within limits (still valid)", [], True),
    "benign_relocate_course": ("Move a course to another term where it is legal (still valid)", [], True),
}


# ---------------------------------------------------------------- plan model

class Case:
    def __init__(self, student, transcript, major, start, plan, catalog, offerings):
        self.student = student
        self.transcript = transcript
        self.major = major
        self.start = start
        self.plan = plan
        self.catalog = catalog
        self.offerings = offerings
        self.limits = config.workload()
        strict = set(major.get("min_grade_applies_to", []))
        self.states = rules.course_states(transcript, strict, major.get("min_grade", "C"))

    def done(self, code: str) -> bool:
        return self.states.get(code, {}).get("state") in rules.SATISFIED_STATES

    def units(self, course: dict) -> int:
        code = course.get("code")
        if code in rules.ELECTIVE_CODES:
            return int(course.get("units") or 0)
        return config.course_amount(self.catalog[code])

    def season(self, idx: int, plan=None) -> str:
        return rules.parse_term((plan or self.plan)[idx]["term"])[1]

    def term_units(self, plan, idx: int) -> int:
        return sum(self.units(c) for c in plan[idx]["courses"])

    def term_cap(self, plan, idx: int) -> int:
        if self.season(idx, plan) == "Summer":
            return self.limits["max_summer"]
        return self.limits["max_per_term"]

    def where(self, plan, code: str) -> int | None:
        for i, t in enumerate(plan):
            if any(c.get("code") == code for c in t["courses"]):
                return i
        return None

    def real_codes(self, plan, idx: int) -> list[str]:
        return [c["code"] for c in plan[idx]["courses"] if c.get("code") not in rules.ELECTIVE_CODES]

    def offered(self, code: str, season: str) -> bool:
        off = self.offerings.get(code)
        return bool(off) and season in off["terms"]

    def meeting(self, code: str, season: str):
        off = self.offerings.get(code) or {}
        sched = (off.get("schedule") or {}).get(season)
        return rules._meeting_interval(sched) if isinstance(sched, dict) else None

    def placeable_meeting(self, code: str, season: str) -> bool:
        """Offered with a dated meeting, or offered and allowed to be undated."""
        if not self.offered(code, season):
            return False
        return self.meeting(code, season) is not None or bool(self.offerings[code].get("undated_ok"))

    def overlaps(self, plan, idx: int, code: str) -> list[str]:
        season = self.season(idx, plan)
        mine = self.meeting(code, season)
        if mine is None:
            return []
        days, s, e = mine
        hits = []
        for other in self.real_codes(plan, idx):
            if other == code or not self.offered(other, season):
                continue
            theirs = self.meeting(other, season)
            if theirs and days & theirs[0] and s < theirs[2] and theirs[1] < e:
                hits.append(other)
        return hits

    def prereq_tree(self, code: str):
        return rules.prereqs_as_tree(self.catalog[code].get("prereqs"))

    def prereqs_ok_at(self, plan, code: str, idx: int) -> bool:
        def met(p: str) -> bool:
            if p not in self.catalog and not self.done(p):
                return True  # validator does not enforce prerequisites missing from the catalog
            at = self.where(plan, p)
            return self.done(p) or (at is not None and at < idx and p != code)
        return rules.prereq_met(self.prereq_tree(code), met)

    def dependents_after(self, plan, code: str, idx: int) -> bool:
        """Every planned course listing `code` as a prerequisite stays strictly after idx."""
        for j, t in enumerate(plan):
            for other in self.real_codes(plan, j):
                if other == code or other not in self.catalog:
                    continue
                if code in rules.iter_prereq_leaves(self.prereq_tree(other)) and j <= idx:
                    return False
        return True

    def has_dependents(self, plan, code: str) -> bool:
        for j in range(len(plan)):
            for other in self.real_codes(plan, j):
                if other != code and other in self.catalog and code in rules.iter_prereq_leaves(self.prereq_tree(other)):
                    return True
        return False


def _remove(plan, idx: int, code: str) -> dict:
    courses = plan[idx]["courses"]
    for k, c in enumerate(courses):
        if c.get("code") == code:
            return courses.pop(k)
    raise KeyError(code)


def _electives_for(units: int, lo: int, hi: int) -> list[dict]:
    """Split `units` into placeholders each within [lo, hi]."""
    if units <= 0:
        return []
    n = math.ceil(units / hi)
    base, extra = divmod(units, n)
    parts = [base + (1 if k < extra else 0) for k in range(n)]
    if any(p < lo for p in parts):
        return []
    return [{"code": "ELECTIVE", "units": p} for p in parts]


def _term_label_before(term: str) -> str:
    year, season = rules.parse_term(term)
    if season == "Spring":
        return rules.format_term(year - 1, "Fall")
    if season == "Summer":
        return rules.format_term(year, "Spring")
    return rules.format_term(year, "Summer")


# ---------------------------------------------------------------- operators
# Each generator yields (detail, mutated_plan, offerings_override_or_None).

def gen_completed_course(cs: Case):
    for code, st in sorted(cs.states.items()):
        if st.get("state") != "satisfied" or code not in cs.catalog:
            continue
        u = config.course_amount(cs.catalog[code])
        for i in range(len(cs.plan)):
            if cs.term_units(cs.plan, i) + u <= cs.term_cap(cs.plan, i):
                p = copy.deepcopy(cs.plan)
                p[i]["courses"].append({"code": code})
                yield f"{code} added to {p[i]['term']}", p, None
                break


def gen_in_progress_course(cs: Case):
    for code, st in sorted(cs.states.items()):
        if st.get("state") != "in_progress" or code not in cs.catalog:
            continue
        u = config.course_amount(cs.catalog[code])
        for i in range(len(cs.plan)):
            if cs.term_units(cs.plan, i) + u <= cs.term_cap(cs.plan, i):
                p = copy.deepcopy(cs.plan)
                p[i]["courses"].append({"code": code})
                yield f"{code} added to {p[i]['term']}", p, None
                break


def gen_unknown_course(cs: Case):
    for i in range(len(cs.plan)):
        p = copy.deepcopy(cs.plan)
        code = f"ZZZ-{900 + i}"
        p[i]["courses"].append({"code": code})
        yield f"{code} added to {p[i]['term']}", p, None


def gen_duplicate_course(cs: Case):
    for i in range(len(cs.plan)):
        for code in cs.real_codes(cs.plan, i):
            u = config.course_amount(cs.catalog[code])
            for j in range(i + 1, len(cs.plan)):
                season = cs.season(j)
                if not cs.placeable_meeting(code, season):
                    continue
                if cs.term_units(cs.plan, j) + u > cs.term_cap(cs.plan, j):
                    continue
                p = copy.deepcopy(cs.plan)
                p[j]["courses"].append({"code": code})
                if cs.overlaps(p, j, code):
                    continue
                yield f"{code} in {p[i]['term']} repeated in {p[j]['term']}", p, None
                break


def gen_wrong_season(cs: Case):
    for i in range(len(cs.plan)):
        for code in cs.real_codes(cs.plan, i):
            terms = set((cs.offerings.get(code) or {}).get("terms") or [])
            if len(terms & {"Fall", "Spring"}) != 1:
                continue
            for j in range(len(cs.plan)):
                if j == i or cs.season(j) not in {"Fall", "Spring"} or cs.season(j) in terms:
                    continue
                p = copy.deepcopy(cs.plan)
                _remove(p, i, code)
                p[j]["courses"].append({"code": code})
                if cs.term_units(p, j) > cs.term_cap(p, j):
                    continue
                if not cs.prereqs_ok_at(p, code, j) or not cs.dependents_after(p, code, j):
                    continue
                yield f"{code} ({'/'.join(sorted(terms))} only) moved {p[i]['term']} -> {p[j]['term']}", p, None


def gen_time_overlap(cs: Case):
    found = False
    for i in range(len(cs.plan)):
        for code in cs.real_codes(cs.plan, i):
            for j in range(len(cs.plan)):
                if j == i:
                    continue
                season = cs.season(j)
                if not cs.offered(code, season) or cs.meeting(code, season) is None:
                    continue
                p = copy.deepcopy(cs.plan)
                _remove(p, i, code)
                p[j]["courses"].append({"code": code})
                if cs.term_units(p, j) > cs.term_cap(p, j):
                    continue
                if not cs.prereqs_ok_at(p, code, j) or not cs.dependents_after(p, code, j):
                    continue
                hits = cs.overlaps(p, j, code)
                if hits:
                    found = True
                    yield f"{code} moved {p[i]['term']} -> {p[j]['term']}, overlaps {', '.join(hits)}", p, None
    if found:
        return
    # No real overlap exists in this student's plan: give two co-scheduled courses the same meeting.
    for i in range(len(cs.plan)):
        season = cs.season(i)
        codes = [c for c in cs.real_codes(cs.plan, i) if cs.meeting(c, season) is not None]
        if len(codes) >= 2:
            a, b = codes[0], codes[1]
            off = copy.deepcopy(cs.offerings)
            same = {"days": ["Mon"], "start": "08:00", "end": "08:50"}
            off[a]["schedule"][season] = dict(same)
            off[b]["schedule"][season] = dict(same)
            yield f"{a} and {b} in {cs.plan[i]['term']} given the same {season} meeting (synthetic)", copy.deepcopy(cs.plan), off


def gen_prereq_order(cs: Case):
    for i in range(len(cs.plan)):
        for code in cs.real_codes(cs.plan, i):
            leaves = [x for x in rules.iter_prereq_leaves(cs.prereq_tree(code)) if cs.where(cs.plan, x) is not None]
            if not leaves:
                continue
            k = min(cs.where(cs.plan, x) for x in leaves)
            for j in range(k, -1, -1):
                season = cs.season(j)
                if not cs.placeable_meeting(code, season):
                    continue
                p = copy.deepcopy(cs.plan)
                _remove(p, i, code)
                p[j]["courses"].append({"code": code})
                if cs.term_units(p, j) > cs.term_cap(p, j) or cs.overlaps(p, j, code):
                    continue
                if not cs.dependents_after(p, code, j) or cs.prereqs_ok_at(p, code, j):
                    continue
                yield f"{code} moved {p[i]['term']} -> {p[j]['term']} (prereq {', '.join(leaves)} not earlier)", p, None
            # Swap the course with one of its planned prerequisites.
            for pre in leaves:
                k = cs.where(cs.plan, pre)
                if k >= i:
                    continue
                if not cs.placeable_meeting(code, cs.season(k)) or not cs.placeable_meeting(pre, cs.season(i)):
                    continue
                p = copy.deepcopy(cs.plan)
                _remove(p, i, code)
                _remove(p, k, pre)
                p[k]["courses"].append({"code": code})
                p[i]["courses"].append({"code": pre})
                if any(cs.term_units(p, x) > cs.term_cap(p, x) for x in (i, k)):
                    continue
                if cs.overlaps(p, k, code) or cs.overlaps(p, i, pre):
                    continue
                if not cs.prereqs_ok_at(p, pre, i) or cs.prereqs_ok_at(p, code, k):
                    continue
                others_ok = all(
                    cs.where(p, d) is None or cs.where(p, d) > i
                    for t in range(len(p)) for d in cs.real_codes(p, t)
                    if d not in (code, pre) and d in cs.catalog
                    and pre in rules.iter_prereq_leaves(cs.prereq_tree(d))
                )
                if not others_ok or not cs.dependents_after(p, code, k):
                    continue
                yield f"{code} swapped with its prereq {pre} ({p[k]['term']} <-> {p[i]['term']})", p, None


def gen_term_overload(cs: Case):
    lo, hi = cs.limits["elective_min"], cs.limits["elective_max"]
    for i in range(len(cs.plan)):
        if cs.season(i) == "Summer":
            continue
        cap = cs.limits["max_per_term"]
        over = cap + 1 - cs.term_units(cs.plan, i)
        for extra in (over, over + 5):
            adds = _electives_for(max(extra, lo), lo, hi)
            if not adds:
                continue
            p = copy.deepcopy(cs.plan)
            p[i]["courses"].extend(adds)
            yield f"{p[i]['term']} raised to {cs.term_units(p, i)} units", p, None


def gen_summer_overload(cs: Case):
    lo, hi = cs.limits["elective_min"], cs.limits["elective_max"]
    for i in range(len(cs.plan) - 1):
        year, season = rules.parse_term(cs.plan[i]["term"])
        nxt = cs.plan[i + 1]["term"]
        if season != "Spring" or rules.parse_term(nxt)[1] == "Summer":
            continue
        label = rules.format_term(year, "Summer")
        for total in (cs.limits["max_summer"] + 1, cs.limits["max_summer"] + 6):
            adds = _electives_for(total, lo, hi)
            if not adds or total > cs.limits["max_per_term"]:
                continue
            p = copy.deepcopy(cs.plan)
            p.insert(i + 1, {"term": label, "courses": adds})
            yield f"{label} inserted with {total} units", p, None


def gen_term_before_start(cs: Case):
    lo, hi = cs.limits["elective_min"], cs.limits["elective_max"]
    label = _term_label_before(cs.plan[0]["term"])
    for u in (lo, 9 if lo <= 9 <= hi else hi):
        p = copy.deepcopy(cs.plan)
        p.insert(0, {"term": label, "courses": [{"code": "ELECTIVE", "units": u}]})
        yield f"{label} (before start {cs.start}) inserted with a {u}-unit elective", p, None


def gen_term_order(cs: Case):
    for i in range(len(cs.plan) - 1):
        p = copy.deepcopy(cs.plan)
        p[i], p[i + 1] = p[i + 1], p[i]
        yield f"{p[i + 1]['term']} and {p[i]['term']} swapped in the list", p, None


def _refill(cs: Case, p, idx: int, units: int) -> bool:
    adds = _electives_for(units, cs.limits["elective_min"], cs.limits["elective_max"])
    if not adds:
        return False
    p[idx]["courses"].extend(adds)
    return True


def gen_missing_required(cs: Case):
    for code in cs.major.get("required_courses") or []:
        i = cs.where(cs.plan, code)
        if i is None or cs.has_dependents(cs.plan, code):
            continue
        p = copy.deepcopy(cs.plan)
        _remove(p, i, code)
        if _refill(cs, p, i, config.course_amount(cs.catalog[code])):
            yield f"required {code} dropped from {p[i]['term']}", p, None


def gen_missing_group_course(cs: Case):
    planned = {c for t in cs.plan for c in [x["code"] for x in t["courses"]] if c not in rules.ELECTIVE_CODES}
    done = {c for c in cs.states if cs.done(c)}
    required = set(cs.major.get("required_courses") or [])
    before = rules.requirement_progress(cs.major, done | planned)
    if any(g["still_needed"] > 0 for g in before["groups"]):
        return
    for code in sorted(planned - required):
        if cs.has_dependents(cs.plan, code):
            continue
        after = rules.requirement_progress(cs.major, (done | planned) - {code})
        if not any(g["still_needed"] > 0 for g in after["groups"]):
            continue
        i = cs.where(cs.plan, code)
        p = copy.deepcopy(cs.plan)
        _remove(p, i, code)
        if _refill(cs, p, i, config.course_amount(cs.catalog[code])):
            yield f"group course {code} dropped from {p[i]['term']}", p, None


def gen_unit_shortfall(cs: Case):
    for i in range(len(cs.plan)):
        for k, c in enumerate(cs.plan[i]["courses"]):
            if c.get("code") in rules.ELECTIVE_CODES:
                p = copy.deepcopy(cs.plan)
                removed = p[i]["courses"].pop(k)
                yield f"{removed['units']}-unit elective removed from {p[i]['term']}", p, None
                break


def gen_elective_out_of_range(cs: Case):
    bad_values = (0, cs.limits["elective_max"] + 1, cs.limits["elective_max"] + 12)
    for i in range(len(cs.plan)):
        for k, c in enumerate(cs.plan[i]["courses"]):
            if c.get("code") in rules.ELECTIVE_CODES:
                for v in bad_values:
                    p = copy.deepcopy(cs.plan)
                    p[i]["courses"][k]["units"] = v
                    yield f"elective in {p[i]['term']} set to {v} units", p, None
                break


def gen_benign_reorder(cs: Case):
    rng = random.Random(SEED)
    for i in range(len(cs.plan)):
        if len(cs.plan[i]["courses"]) < 2:
            continue
        p = copy.deepcopy(cs.plan)
        original = list(p[i]["courses"])
        while p[i]["courses"] == original:
            rng.shuffle(p[i]["courses"])
        yield f"courses in {p[i]['term']} reordered", p, None


def gen_benign_move_elective_units(cs: Case):
    lo, hi = cs.limits["elective_min"], cs.limits["elective_max"]
    floor = cs.limits["min_per_term"]
    for a in range(len(cs.plan)):
        for k, c in enumerate(cs.plan[a]["courses"]):
            if c.get("code") not in rules.ELECTIVE_CODES:
                continue
            u = int(c.get("units") or 0)
            for b in range(len(cs.plan)):
                if b == a:
                    continue
                room = cs.term_cap(cs.plan, b) - cs.term_units(cs.plan, b)
                move = min(3, room)
                if move < 1 or u - move < lo:
                    continue
                last = len(cs.plan) - 1
                if cs.season(a) != "Summer" and a != last and cs.term_units(cs.plan, a) - move < floor:
                    continue
                if move < lo:
                    continue
                p = copy.deepcopy(cs.plan)
                p[a]["courses"][k]["units"] = u - move
                p[b]["courses"].append({"code": "ELECTIVE", "units": move})
                yield f"{move} elective units moved {p[a]['term']} -> {p[b]['term']}", p, None
            break


def gen_benign_relocate_course(cs: Case):
    floor = cs.limits["min_per_term"]
    last = len(cs.plan) - 1
    for i in range(len(cs.plan)):
        for code in cs.real_codes(cs.plan, i):
            u = config.course_amount(cs.catalog[code])
            for j in range(len(cs.plan)):
                if j == i:
                    continue
                season = cs.season(j)
                if not cs.placeable_meeting(code, season):
                    continue
                p = copy.deepcopy(cs.plan)
                _remove(p, i, code)
                p[j]["courses"].append({"code": code})
                if cs.term_units(p, j) > cs.term_cap(p, j):
                    continue
                if cs.season(i) != "Summer" and i != last and cs.term_units(p, i) < floor:
                    continue
                if not p[i]["courses"]:
                    continue
                if cs.overlaps(p, j, code):
                    continue
                if not cs.prereqs_ok_at(p, code, j) or not cs.dependents_after(p, code, j):
                    continue
                yield f"{code} moved {p[i]['term']} -> {p[j]['term']}", p, None


GENERATORS = {name: globals()[f"gen_{name}"] for name in OPERATORS}


# ---------------------------------------------------------------- run

def judge(cs: Case, op: str, detail: str, plan, offerings_override):
    desc, needles, expect_valid = OPERATORS[op]
    offerings = offerings_override or cs.offerings
    verdict = rules.validate_plan(plan, cs.transcript, cs.major, cs.catalog, offerings, cs.start)
    errors = list(verdict["errors"])
    valid = bool(verdict["valid"])
    if expect_valid:
        right = valid
        isolated = valid and not errors
    else:
        right = (not valid) and any(any(n in e for n in needles) for e in errors)
        isolated = right and len(errors) == 1
    return {
        "student": cs.student["id"],
        "operator": op,
        "detail": detail,
        "expect_valid": expect_valid,
        "accepted_without_validator": True,
        "accepted_with_validator": valid,
        "right_reason": right,
        "isolated": isolated,
        "synthetic_offering_edit": offerings_override is not None,
        "errors": errors,
    }


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def run():
    catalog, majors, offerings = _load()
    manifest = json.loads((OUT_DIR / "students_manifest.json").read_text())
    rng = random.Random(SEED)
    parents, rows, skipped = [], [], []
    for student in manifest["students"]:
        transcript, major, start = _student_case(student, majors)
        result = solve_schedule(
            transcript, major, catalog, offerings, start,
            SolveOptions(objective="fastest", num_plans=1, time_limit_s=TIME_LIMIT_S),
        )
        if not result.plans:
            skipped.append({"student": student["id"], "reason": result.diagnosis or "no plan"})
            continue
        plan = result.plans[0]
        verdict = rules.validate_plan(plan, transcript, major, catalog, offerings, start)
        parents.append({
            "student": student["id"], "valid": bool(verdict["valid"]),
            "terms": len(plan), "graduation": verdict["summary"].get("projected_graduation_term"),
        })
        if not verdict["valid"]:
            skipped.append({"student": student["id"], "reason": "parent plan invalid: " + "; ".join(verdict["errors"][:3])})
            continue
        cs = Case(student, transcript, major, start, plan, catalog, offerings)
        for op, gen in GENERATORS.items():
            candidates = list(gen(cs))
            picked = rng.sample(candidates, min(PER_OPERATOR, len(candidates)))
            for detail, p, off in picked:
                rows.append(judge(cs, op, detail, p, off))
        print(f"{student['id']}: {sum(1 for r in rows if r['student'] == student['id'])} cases")
    return parents, rows, skipped


def summarize(rows):
    by_op = []
    for op, (desc, _needles, expect_valid) in OPERATORS.items():
        sub = [r for r in rows if r["operator"] == op]
        n = len(sub)
        by_op.append({
            "operator": op, "description": desc, "expect_valid": expect_valid, "n": n,
            "students": len({r["student"] for r in sub}),
            "accepted_without": n,
            "accepted_with": sum(r["accepted_with_validator"] for r in sub),
            "right_reason": sum(r["right_reason"] for r in sub),
            "isolated": sum(r["isolated"] for r in sub),
            "synthetic": sum(r["synthetic_offering_edit"] for r in sub),
        })
    mut = [r for r in rows if not r["expect_valid"]]
    ben = [r for r in rows if r["expect_valid"]]
    caught = sum(not r["accepted_with_validator"] for r in mut)
    false_rejects = sum(not r["accepted_with_validator"] for r in ben)
    return {
        "mutations": len(mut),
        "mutation_operators": sum(1 for o in OPERATORS.values() if not o[2]),
        "caught_with_validator": caught,
        "caught_ci95": wilson(caught, len(mut)),
        "right_reason": sum(r["right_reason"] for r in mut),
        "isolated": sum(r["isolated"] for r in mut),
        "false_accepts_without_validator": len(mut),
        "benign": len(ben),
        "false_rejects": false_rejects,
        "benign_accepted_ci95": wilson(len(ben) - false_rejects, len(ben)),
        "by_operator": by_op,
    }


def render(meta, parents, skipped, summary, rows) -> str:
    s = summary
    lo, hi = s["caught_ci95"]
    blo, bhi = s["benign_accepted_ci95"]
    op_lines = []
    for o in s["by_operator"]:
        if o["expect_valid"]:
            continue
        syn = f" ({o['synthetic']} synthetic)" if o["synthetic"] else ""
        op_lines.append(
            f"| `{o['operator']}` | {o['description']} | {o['n']}{syn} | {o['students']} | "
            f"{o['accepted_without']} | {o['accepted_with']} | {o['right_reason']} | {o['isolated']} |"
        )
    ben_lines = [
        f"| `{o['operator']}` | {o['description']} | {o['n']} | {o['students']} | {o['accepted_with']} |"
        for o in s["by_operator"] if o["expect_valid"]
    ]
    missed = [r for r in rows if not r["expect_valid"] and r["accepted_with_validator"]]
    wrong = [r for r in rows if not r["expect_valid"] and not r["accepted_with_validator"] and not r["right_reason"]]
    rejected_benign = [r for r in rows if r["expect_valid"] and not r["accepted_with_validator"]]
    notes = []
    for title, items in (("Mutations the validator accepted", missed),
                         ("Rejected, but not for the injected reason", wrong),
                         ("Benign edits the validator rejected", rejected_benign)):
        if items:
            notes.append(f"\n### {title}\n")
            for r in items[:15]:
                notes.append(f"- `{r['student']}` `{r['operator']}`: {r['detail']} -> {'; '.join(r['errors'][:2]) or 'no errors'}")
    skipped_lines = "\n".join(f"- `{x['student']}`: {x['reason']}" for x in skipped) or "- none"
    return f"""# Guardrail Mutation Suite

Generated by `PLANNER_DATASET=cmu python eval_mutations.py` on `{meta['generated_at_utc']}` (seed {meta['seed']}, up to {meta['per_operator']} instances per operator per student). No live model call. Raw cases: [`MUTATION_RAW.json`](MUTATION_RAW.json).

## Summary

- **Parent plans:** {sum(p['valid'] for p in parents)} / {len(parents)} CP-SAT fastest plans passed `validate_plan` (one per synthetic CMU student).
- **Invalid mutations:** {s['mutations']} across {s['mutation_operators']} operators. Without the validator all {s['false_accepts_without_validator']} would be accepted. With `validate_plan`, **{s['caught_with_validator']} / {s['mutations']} rejected** (95% CI {lo:.1%}-{hi:.1%}); **{s['right_reason']} / {s['mutations']}** named the injected violation; **{s['isolated']} / {s['mutations']}** had it as the only error.
- **Benign edits (false-reject check):** **{s['benign'] - s['false_rejects']} / {s['benign']} accepted** (95% CI {blo:.1%}-{bhi:.1%}).

## Method

CP-SAT builds a `fastest` plan for each of the 12 synthetic students. Each operator copies the plan and breaks one rule. Candidates are found with checks written for this suite (offering seasons, meeting intervals, prerequisite trees, unit caps), not with `validate_plan`. Up to {meta['per_operator']} candidates per operator per student are sampled with a fixed seed. "Isolated" is a property of how cleanly the mutation was built, not a validator metric: removing an elective, for example, breaks both the elective budget and the 360-unit total.

## Invalid mutations

| Operator | Change | Cases | Students | Accepted without validator | Accepted with validator | Right reason | Isolated |
|---|---|---|---|---|---|---|---|
{chr(10).join(op_lines)}

## Benign edits

| Operator | Change | Cases | Students | Accepted with validator |
|---|---|---|---|---|
{chr(10).join(ben_lines)}
{chr(10).join(notes)}

## Skipped students

{skipped_lines}

## What this does not show

These mutations are generated, not model output. They show which rule violations the server check catches, not how often a live model produces them. `time_overlap` uses real meeting times when a legal move creates a conflict; rows marked synthetic edit two meetings because no such move existed for that student.
"""


def main():
    parents, rows, skipped = run()
    summary = summarize(rows)
    meta = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": "PLANNER_DATASET=cmu python eval_mutations.py",
        "seed": SEED,
        "per_operator": PER_OPERATOR,
    }
    root = Path(__file__).resolve().parent
    raw = {"metadata": meta, "summary": summary, "parents": parents, "skipped": skipped, "cases": rows}
    (root / "MUTATION_RAW.json").write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (root / "MUTATION_EVAL.md").write_text(render(meta, parents, skipped, summary, rows), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "by_operator"}, indent=2))
    for o in summary["by_operator"]:
        print(f"  {o['operator']:28s} n={o['n']:3d} accepted_with={o['accepted_with']:3d} right={o['right_reason']:3d} isolated={o['isolated']:3d}")


if __name__ == "__main__":
    main()
