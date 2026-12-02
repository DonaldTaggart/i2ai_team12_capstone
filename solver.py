"""Deterministic CP-SAT degree-plan solver.

Produces plans in the exact shape `rules.validate_plan` expects:
  [{"term": "Spring 2027", "courses": [{"code": "CS301"}, {"code": "ELECTIVE", "credits": 3}]}, ...]

No LLM calls. OR-Tools CP-SAT only.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from typing import Any

from ortools.sat.python import cp_model

import config
import rules
from data_checks import iter_prereq_leaves, normalize_code, prereqs_as_tree

ELECTIVE = "ELECTIVE"
DEFAULT_HORIZON = 8  # remaining Fall/Spring terms (summers extra when enabled)
SOLVE_TIME_LIMIT_S = 10.0


@dataclass
class SolveOptions:
    objective: str = "fastest"  # fastest | balanced | preferences
    include_summer: bool = False
    horizon_terms: int = DEFAULT_HORIZON  # count of Fall/Spring slots in the horizon
    num_plans: int = 2
    time_limit_s: float = SOLVE_TIME_LIMIT_S
    prefer_max_credits: int | None = None  # soft preference: stay near this load
    avoid_friday: bool = False
    light_term: str | None = None  # term label to keep light (≤12 if possible)
    allow_soft_min_credits: bool = False  # if True, min credits is soft from the start
    preferences_note: str = ""
    # Symmetric difference of (course, term) assignments required between alternatives.
    # None uses config.min_plan_assignment_distance() (default 4).
    min_assignment_distance: int | None = None
    friday_hard: bool = False  # forbid Friday meetings; may fall back to a soft penalty
    # Weekday plus time-of-day windows. A class hits a window when it meets on one
    # of the days and its start time is in [start, end). Times are HH:MM.
    # hard forbids those meetings; otherwise the solver minimizes how many remain.
    avoid_windows: tuple = ()
    window_strength: str = "medium"
    light_max: int | None = None  # workload cap for light_term; default is the full-time minimum
    # Hard per-term maximums, absolute labels such as "Spring 2028". Tighter than the dataset cap.
    term_caps: dict | None = None
    # Soft-goal strengths. Weights live in config; the model only picks a category.
    light_strength: str = "medium"
    friday_strength: str = "medium"
    prefer_strength: str = "medium"
    # "above_graduation" moves that one goal above on-time graduation.
    # Ignored unless the student explicitly traded graduation off.
    light_priority: str = "default"
    friday_priority: str = "default"
    prefer_priority: str = "default"
    # Extra terms past the fastest finish. Honored only for goals with priority
    # above_graduation. 0 with that priority means one term.
    allow_delay_terms: int = 0
    # Hard "must graduate by this term". Absolute label.
    graduate_by: str | None = None
    # When True, do not retry with a longer horizon or a soft minimum. Used by the
    # request preflight so an impossible cap fails quickly.
    skip_relaxations: bool = False
    # Calibration overrides. None uses config.
    strength_weights: dict | None = None
    strength_fractions: dict | None = None
    preferred_base_weight: int | None = None


@dataclass
class SolveResult:
    feasible: bool
    plans: list[list[dict]]  # each plan = list of {term, courses}
    objective: str
    diagnosis: str | None = None
    solve_times_s: list[float] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def _build_horizon(start_term: str, include_summer: bool, horizon_fs: int) -> list[str]:
    """Build chronological term labels starting at start_term.

    horizon_fs counts Fall+Spring terms to include; summers are inserted when enabled
    and do not count against horizon_fs.
    """
    terms: list[str] = []
    cur = start_term
    fs_count = 0
    # safety cap
    for _ in range(horizon_fs * 3 + 5):
        season = rules.parse_term(cur)[1]
        if season == "Summer":
            if include_summer:
                terms.append(cur)
            cur = rules.next_term(cur, include_summer=True)
            continue
        terms.append(cur)
        fs_count += 1
        if fs_count >= horizon_fs:
            break
        cur = rules.next_term(cur, include_summer=include_summer)
        # if next is summer and we want summers, the loop will pick it up
    return terms


def _meeting(offerings: dict, code: str, season: str):
    info = offerings.get(code) or {}
    schedule = (info.get("schedule") or {}).get(season)
    if not isinstance(schedule, dict):
        return None
    return rules._meeting_interval(schedule)


def _slot_ok(offerings: dict, code: str, season: str) -> bool:
    """True when the course can be placed in this season.

    A dated meeting is required unless the offering row is explicitly undated
    (CMU sections that are marked offered but have blank days and times).
    """
    info = offerings.get(code) or {}
    if season not in (info.get("terms") or []):
        return False
    if _meeting(offerings, code, season) is not None:
        return True
    return bool(info.get("undated_ok"))


def _offerable(offerings: dict, code: str) -> bool:
    info = offerings.get(code) or {}
    return any(_slot_ok(offerings, code, season) for season in (info.get("terms") or []))


def plan_assignments(plan: list[dict]) -> set[tuple[str, str]]:
    """Non-elective (course, term label) pairs. Elective placeholders are not compared."""
    assigned = set()
    for term in plan:
        for course in term.get("courses") or []:
            code = course.get("code")
            if code in rules.ELECTIVE_CODES:
                continue
            assigned.add((code, term["term"]))
    return assigned


def assignment_distance(plan_a: list[dict], plan_b: list[dict]) -> int:
    """Symmetric difference of course-term assignments."""
    return len(plan_assignments(plan_a).symmetric_difference(plan_assignments(plan_b)))


def _courses_overlap(offerings: dict, a: str, b: str, season: str) -> bool:
    ma, mb = _meeting(offerings, a, season), _meeting(offerings, b, season)
    if not ma or not mb:
        return False
    da, sa, ea = ma
    db, sb, eb = mb
    return bool(da & db) and sa < eb and sb < ea


def _satisfied_and_needed(transcript, major, catalog):
    strict = set(major.get("min_grade_applies_to", []))
    states = rules.course_states(transcript, strict, major.get("min_grade", "C"))
    done = {c for c, s in states.items() if s["state"] in rules.SATISFIED_STATES}
    retakes = sorted(c for c, s in states.items() if s["state"] == "passed_below_min")
    progress = rules.requirement_progress(major, done)
    missing_required = list(progress["missing_required"])
    # include retakes that are also in required / will be needed
    for c in retakes:
        if c not in missing_required and c in major.get("required_courses", []):
            missing_required.append(c)
        elif c not in missing_required:
            # retake of a group option or other — still must schedule
            missing_required.append(c)
    return states, done, retakes, progress, missing_required


def _candidate_pool(major, catalog, offerings, done, progress, retakes) -> list[str]:
    """Courses the solver may schedule."""
    pool = set()
    for c in major.get("required_courses", []):
        if c not in done:
            pool.add(c)
    for c in retakes:
        pool.add(c)
    for g in progress["groups"]:
        if g["still_needed"] > 0:
            for opt in g["options_remaining"]:
                # options_remaining = not yet in satisfied; also allow not-done
                if opt not in done:
                    pool.add(opt)
    for group in major.get("groups") or []:
        for bundle in group.get("bundle_options") or []:
            for code in iter_prereq_leaves(bundle):
                if code not in done:
                    pool.add(code)
    return sorted(c for c in pool if c in catalog and c in offerings)


def _expand_pool(pool: list[str], catalog: dict, offerings: dict, done: set[str]) -> list[str]:
    """Add offerable prerequisites of courses that are not already satisfied.

    A finished course does not pull its prerequisites back into the schedule.
    Leaves missing from the catalog are not added; the prereq encoding treats
    those as unenforced.
    """
    expanded = set(pool)
    stack = [code for code in pool if code not in done]
    while stack:
        code = stack.pop()
        tree = prereqs_as_tree(catalog.get(code, {}).get("prereqs"))
        for leaf in iter_prereq_leaves(tree):
            if leaf in done or leaf in expanded:
                continue
            if leaf in catalog and _offerable(offerings, leaf):
                expanded.add(leaf)
                stack.append(leaf)
    return sorted(expanded)


def _prereq_ok_exprs(model, tree, code_term_vars, term_idx, done_set, planned_codes,
                     catalog=None, relaxed=None):
    """Return a BoolVar / literal that is true iff the prereq tree is satisfied
    by done coursework or a strictly earlier scheduled term."""
    if tree is None:
        return model.NewConstant(1)
    if isinstance(tree, str):
        leaf = tree
        if catalog is not None and leaf not in catalog and leaf not in done_set:
            if relaxed is not None and leaf not in relaxed:
                relaxed.append(leaf)
            return model.NewConstant(1)
        if leaf in done_set:
            return model.NewConstant(1)
        # scheduled in some earlier term?
        lits = []
        for t_earlier in range(term_idx):
            var = code_term_vars.get((leaf, t_earlier))
            if var is not None:
                lits.append(var)
        if not lits:
            # prereq not in pool and not done → impossible to satisfy
            return model.NewConstant(0)
        if len(lits) == 1:
            return lits[0]
        v = model.NewBoolVar(f"pre_{leaf}_before_{term_idx}")
        model.AddMaxEquality(v, lits)  # OR
        return v
    if isinstance(tree, dict):
        if "and" in tree:
            parts = [_prereq_ok_exprs(model, x, code_term_vars, term_idx, done_set, planned_codes,
                                      catalog, relaxed)
                     for x in tree["and"]]
            if not parts:
                return model.NewConstant(1)
            v = model.NewBoolVar(f"and_pre_{term_idx}_{id(tree)}")
            # v <=> all parts
            model.AddBoolAnd(parts).OnlyEnforceIf(v)
            model.AddBoolOr([p.Not() for p in parts] + [v])
            # simpler: just use AddBoolAnd when enforcing; return multi via And
            # Actually for use as EnforceIf we need a single literal.
            # Re-build with MinEquality for AND of bools:
            model.AddMinEquality(v, parts)
            return v
        if "or" in tree:
            parts = [_prereq_ok_exprs(model, x, code_term_vars, term_idx, done_set, planned_codes,
                                      catalog, relaxed)
                     for x in tree["or"]]
            if not parts:
                return model.NewConstant(0)
            v = model.NewBoolVar(f"or_pre_{term_idx}_{id(tree)}")
            model.AddMaxEquality(v, parts)
            return v
    if isinstance(tree, list):
        return _prereq_ok_exprs(model, {"and": tree}, code_term_vars, term_idx, done_set, planned_codes)
    return model.NewConstant(1)


def _earned_credits(states) -> int:
    # credit counts for satisfied / in_progress / passed_below_min (retake doesn't double-count)
    return sum(s["credits"] for s in states.values() if s["state"] != "not_passed")


def solve_schedule(
    transcript: list[dict],
    major: dict,
    catalog: dict,
    offerings: dict,
    start_term: str,
    options: SolveOptions | None = None,
) -> SolveResult:
    """Solve for k alternative plans. Returns SolveResult."""
    options = options or SolveOptions()
    states, done, retakes, progress, missing_required = _satisfied_and_needed(
        transcript, major, catalog
    )
    pool = _expand_pool(
        _candidate_pool(major, catalog, offerings, done, progress, retakes),
        catalog, offerings, done,
    )
    earned = _earned_credits(states)
    needed_total = config.graduation_total(major)
    credit_gap = max(0, needed_total - earned)

    # Structured credits still needed (for info)
    structured_remaining = sum(catalog[c]["credits"] for c in missing_required if c in catalog)
    for g in progress["groups"]:
        if g["still_needed"] <= 0:
            continue
        opts = [o for o in g["options_remaining"] if o in catalog]
        if opts:
            cheapest = sorted(catalog[o]["credits"] for o in opts)[: g["still_needed"]]
            structured_remaining += sum(cheapest)

    meta = {
        "start_term": start_term,
        "pool_size": len(pool),
        "missing_required": missing_required,
        "retakes": retakes,
        "earned_credits": earned,
        "credit_gap": credit_gap,
        "groups_still_needed": [
            {"name": g["name"], "still_needed": g["still_needed"],
             "options": g["options_remaining"]}
            for g in progress["groups"] if g["still_needed"] > 0
        ],
    }

    # Try increasingly relaxed settings
    attempts = [
        dict(horizon=options.horizon_terms, summer=options.include_summer,
             soft_min=options.allow_soft_min_credits, label="default"),
        dict(horizon=options.horizon_terms, summer=True,
             soft_min=options.allow_soft_min_credits, label="add_summer"),
        dict(horizon=max(options.horizon_terms, 10), summer=True,
             soft_min=False, label="horizon_10_summer"),
        dict(horizon=max(options.horizon_terms, 12), summer=True,
             soft_min=True, label="horizon_12_soft_min"),
    ]
    # Deduplicate identical attempts
    seen_attempt = set()
    uniq_attempts = []
    for a in attempts:
        key = (a["horizon"], a["summer"], a["soft_min"])
        if key not in seen_attempt:
            seen_attempt.add(key)
            uniq_attempts.append(a)
    if options.skip_relaxations:
        uniq_attempts = uniq_attempts[:1]

    last_diagnosis = None
    for attempt in uniq_attempts:
        opt = replace(
            options,
            include_summer=attempt["summer"],
            horizon_terms=attempt["horizon"],
            allow_soft_min_credits=attempt["soft_min"],
        )
        result = _solve_once(
            transcript, major, catalog, offerings, start_term, opt,
            states, done, retakes, progress, missing_required, pool, earned, meta,
        )
        if result.feasible:
            if attempt["label"] != "default":
                relax = (
                    f"Feasible after relaxation: {attempt['label']} "
                    f"(horizon={attempt['horizon']}, summer={attempt['summer']}, "
                    f"soft_min={attempt['soft_min']})"
                )
                result.diagnosis = f"{result.diagnosis} {relax}".strip() if result.diagnosis else relax
            result.meta = {**meta, **result.meta, "relaxation": attempt["label"]}
            _attach_plan_notes(result, major)
            _annotate_friday(result, offerings, opt)
            _annotate_windows(result, offerings, opt)
            return result
        last_diagnosis = result.diagnosis

    if options.friday_hard:
        # A hard ban failed. Retry by actually minimizing Friday count (high strength
        # closes the whole gap) instead of only saying that it was minimized.
        softened = replace(
            options,
            friday_hard=False,
            avoid_friday=True,
            friday_strength="high",
            objective="preferences",
        )
        fallback = solve_schedule(
            transcript, major, catalog, offerings, start_term, softened,
        )
        # solve_schedule on the softened options will not re-enter this branch.
        if fallback.feasible:
            message = fallback.meta.get("friday_message") or (
                "No Friday-free plan was feasible, and the Friday count did not go down."
            )
            prior = fallback.diagnosis or ""
            if "minimized" in prior.lower():
                prior = ""
            fallback.diagnosis = f"{prior} {message}".strip()
            return fallback

    if any(isinstance(raw, dict) and raw.get("hard") for raw in (options.avoid_windows or ())):
        softened_windows = tuple(
            {**raw, "hard": False} if isinstance(raw, dict) else raw
            for raw in options.avoid_windows
        )
        softened = replace(
            options,
            avoid_windows=softened_windows,
            window_strength="high",
            objective="preferences",
        )
        fallback = solve_schedule(
            transcript, major, catalog, offerings, start_term, softened,
        )
        if fallback.feasible:
            # Say that the strict rule was relaxed instead of returning it silently.
            fallback.meta["hard_windows_softened"] = True
            _annotate_windows(fallback, offerings, softened)
            return fallback

    return SolveResult(
        feasible=False,
        plans=[],
        objective=options.objective,
        diagnosis=last_diagnosis or "Infeasible under all relaxations tried",
        meta=meta,
    )


def _clean_budget_name(name: str) -> str:
    text = re.sub(r":\s*units\s*$", "", str(name or ""), flags=re.I).strip()
    text = re.sub(r"\s+", " ", text)
    return text or "Degree requirement"


def _budget_scope(name: str, section: str) -> str:
    """University breadth vs a major elective. 'Computer science' is not gen-ed."""
    text = f"{section} {name}".lower()
    if any(phrase in text for phrase in (
        "humanities", "social science", "natural science", "general education",
        "gen ed", "core@cmu", "first-year seminar", "first year seminar", "ethics",
    )):
        return "university"
    if "science and engineering" in text and "computer science" not in text:
        return "university"
    if re.search(r"\buniversity\b", text):
        return "university"
    return "major"


def _budget_chip(scope: str, name: str) -> str:
    title = "University" if scope == "university" else "Major"
    return f"{title}: {_clean_budget_name(name)}"


def _english_list(items: list[str]) -> str:
    items = [item for item in items if item]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def friday_status_message(baseline: int | None, achieved: int,
                          unavoidable: list[str] | None = None,
                          movable: list[str] | None = None) -> str:
    """Honest Friday sentence. Says 'reduced' only when the count actually fell."""
    unavoidable = list(unavoidable or [])
    movable = [code for code in (movable or []) if code not in unavoidable]
    named = _english_list(unavoidable)
    achieved = int(achieved or 0)
    if achieved == 0:
        return "This plan has no Friday classes."
    reduced = baseline is not None and achieved < int(baseline)
    if reduced:
        text = f"Friday classes were reduced from {int(baseline)} to {achieved}."
    elif baseline is not None:
        text = (
            f"Friday classes stayed at {achieved}, so this request did not reduce them."
        )
    else:
        text = f"This plan has {achieved} Friday class" + ("es." if achieved != 1 else ".")
    if named:
        text += f" These courses only meet on Friday: {named}."
    elif movable:
        text += (
            " Moving the remaining Friday courses off Friday would break prerequisites, "
            "term limits, or the graduation term."
        )
    return text


def _friday_codes(plan: list[dict], offerings: dict) -> list[str]:
    found = []
    for term in plan or []:
        try:
            season = rules.parse_term(term.get("term") or "")[1]
        except ValueError:
            continue
        for course in term.get("courses") or []:
            code = str(course.get("code") or "")
            meeting = _meeting(offerings, code, season)
            if meeting and "Fri" in meeting[0]:
                found.append(code)
    return found


def _friday_only(code: str, offerings: dict) -> bool:
    info = offerings.get(code) or {}
    meetings = []
    for season in info.get("terms") or []:
        meeting = _meeting(offerings, code, season)
        if meeting:
            meetings.append(meeting)
    return bool(meetings) and all("Fri" in meeting[0] for meeting in meetings)


def _annotate_friday(result: SolveResult, offerings: dict, options: SolveOptions) -> None:
    if not result.feasible or not result.plans:
        return
    if not (options.avoid_friday or options.friday_hard):
        return
    codes = _friday_codes(result.plans[0], offerings)
    ordered = []
    for code in codes:
        if code not in ordered:
            ordered.append(code)
    unavoidable = [code for code in ordered if _friday_only(code, offerings)]
    movable = [code for code in ordered if code not in unavoidable]
    goals = result.meta.get("goals") or []
    goal = next((item for item in goals if item.get("kind") == "avoid_friday"), None)
    baseline = goal.get("baseline") if goal else None
    achieved = goal.get("achieved") if goal and goal.get("achieved") is not None else len(codes)
    message = friday_status_message(baseline, int(achieved), unavoidable, movable)
    result.meta["friday_message"] = message
    if goal is not None:
        if baseline is not None and int(achieved) < int(baseline):
            goal["note"] = message
            goal["reason"] = None
        else:
            goal["reason"] = message


def window_status_message(hits: list[str], unavoidable: list[str] | None = None,
                          softened: bool = False) -> str | None:
    """Honest time-window sentence, or None when no class meets in the window."""
    if not hits:
        return None
    n = len(hits)
    text = (
        f"{n} class{'es' if n != 1 else ''} in this plan still meet{'s' if n == 1 else ''} "
        f"in the requested time window: {_english_list(hits)}."
    )
    if softened:
        text += (
            " No plan could avoid that window completely, so it was treated as a strong "
            "preference instead of a strict rule."
        )
    unavoidable = [code for code in (unavoidable or []) if code in hits]
    if unavoidable:
        text += f" These courses are only offered at that time: {_english_list(unavoidable)}."
    return text


def _window_only(code: str, offerings: dict, windows: list[dict]) -> bool:
    """True when every dated meeting of the course, in every season offered, hits a window."""
    info = offerings.get(code) or {}
    meetings = [m for m in (_meeting(offerings, code, s) for s in info.get("terms") or []) if m]
    return bool(meetings) and all(
        any(_meeting_hits_window(m, window) for window in windows) for m in meetings
    )


def _annotate_windows(result: SolveResult, offerings: dict, options: SolveOptions) -> None:
    windows = [window for window in (_normalize_window(raw) for raw in (options.avoid_windows or ())) if window]
    if not result.feasible or not result.plans or not windows:
        return
    hits = _window_hits(result.plans[0], offerings, windows)
    result.meta["avoid_window_hits"] = hits
    result.meta["avoid_window_met"] = not hits
    ordered = list(dict.fromkeys(hits))
    unavoidable = [code for code in ordered if _window_only(code, offerings, windows)]
    result.meta["window_message"] = window_status_message(
        ordered, unavoidable, bool(result.meta.get("hard_windows_softened")),
    )


def _attach_plan_notes(result: SolveResult, major: dict) -> None:
    notes = [note for note in (major.get("planner_notes") or []) if note]
    result.meta["planner_notes"] = notes
    result.meta["unit_name"] = config.workload()["name"]
    result.meta["unit_budgets"] = list(major.get("unit_budgets") or [])
    marker = "These units stand in for a requirement that is not one specific course."
    for plan in result.plans:
        labeled = False
        budgets = [
            {
                **budget,
                "remaining": int(budget.get("units") or 0),
            }
            for budget in major.get("unit_budgets") or []
        ]
        for term in plan:
            for course in term.get("courses") or []:
                if course.get("code") not in rules.ELECTIVE_CODES:
                    continue
                if notes and not labeled:
                    course["note"] = marker
                    labeled = True
                amount = int(course.get("units") or course.get("credits") or 0)
                parts = []
                for budget in budgets:
                    if amount <= 0 or budget["remaining"] <= 0:
                        continue
                    used = min(amount, budget["remaining"])
                    amount -= used
                    budget["remaining"] -= used
                    scope = _budget_scope(budget.get("name") or "", budget.get("section") or "")
                    parts.append({
                        "scope": scope,
                        "name": _clean_budget_name(budget.get("name") or ""),
                        "units": used,
                        "label": _budget_chip(scope, budget.get("name") or ""),
                    })
                if parts:
                    dominant = sorted(
                        parts,
                        key=lambda part: (part["units"], part["scope"] == "major"),
                        reverse=True,
                    )[0]
                    course["requirement"] = {
                        "status": "required",
                        "scope": dominant["scope"],
                        "label": dominant["label"],
                        "parts": [
                            {"scope": part["scope"], "label": part["label"], "units": part["units"]}
                            for part in parts
                        ],
                    }


def _solve_once(
    transcript, major, catalog, offerings, start_term, options,
    states, done, retakes, progress, missing_required, pool, earned, base_meta,
) -> SolveResult:
    terms = _build_horizon(start_term, options.include_summer, options.horizon_terms)
    if not terms:
        return SolveResult(False, [], options.objective, "Empty term horizon")

    # Max elective credits we might need: credit_gap, but electives also fill when
    # structured courses don't cover the total. Cap generously.
    needed_total = config.graduation_total(major)
    # Upper bound on elective workload. Min-load packing can ask for more filler
    # than the bare graduation gap, so the domain covers a full horizon of minimums.
    _limits = config.workload()
    max_elective_credits = max(
        needed_total,
        _limits["min_per_term"] * max(options.horizon_terms, 1),
    ) + _limits["max_per_term"]
    # Elective "slots": each term may take up to 2 ELECTIVE placeholders of 1..6 credits
    # Simpler: one elective-credits integer variable per term (0..MAX), unconstrained by time.

    plans: list[list[dict]] = []
    times: list[float] = []
    forbidden_signatures: list[set[tuple]] = []
    goal_reports: list[dict] = []

    target_k = max(1, min(options.num_plans, 3))
    diagnosis = None

    for alt_idx in range(target_k):
        t0 = time.perf_counter()
        model = cp_model.CpModel()

        # x[code, t] in pool
        x: dict[tuple[str, int], cp_model.IntVar] = {}
        for code in pool:
            for t, label in enumerate(terms):
                season = rules.parse_term(label)[1]
                if not _slot_ok(offerings, code, season):
                    continue
                x[(code, t)] = model.NewBoolVar(f"x_{code}_{t}")

        # Each pool course at most once
        for code in pool:
            vars_c = [x[(code, t)] for t in range(len(terms)) if (code, t) in x]
            if vars_c:
                model.Add(sum(vars_c) <= 1)
            else:
                # required course with no offerable slot in horizon → will fail via required constraints
                pass

        # Required / retakes must be scheduled exactly once (if offerable)
        must = []
        for code in missing_required:
            if code not in pool:
                continue
            vars_c = [x[(code, t)] for t in range(len(terms)) if (code, t) in x]
            if not vars_c:
                diagnosis = (
                    f"Infeasible: no offerable term in horizon for required/retake course {code} "
                    f"(offered seasons: {offerings.get(code, {}).get('terms')})"
                )
                return SolveResult(False, [], options.objective, diagnosis, times,
                                   {"terms": terms})
            model.Add(sum(vars_c) == 1)
            must.append(code)

        # Choose-N groups. A bundle (AND of courses) counts as one option and does
        # not also count as a single course, so a two-course sequence is not half-met.
        raw_groups = {g.get("name"): g for g in major.get("groups") or []}
        for g in progress["groups"]:
            need = g["still_needed"]
            if need <= 0:
                continue
            source = raw_groups.get(g["name"], {})
            bundles = []
            bundled_codes = set()
            for bundle in source.get("bundle_options") or []:
                members = [code for code in iter_prereq_leaves(bundle) if code]
                if members:
                    bundles.append(members)
                    bundled_codes.update(members)
            opt_vars = []
            for opt in g["options_remaining"]:
                if opt in bundled_codes:
                    continue
                vars_c = [x[(opt, t)] for t in range(len(terms)) if (opt, t) in x]
                if not vars_c:
                    continue
                taken = model.NewBoolVar(f"grp_{g['name']}_{opt}")
                model.Add(sum(vars_c) == taken)
                opt_vars.append(taken)
            for members in bundles:
                member_flags = []
                offerable_bundle = True
                for member in members:
                    vars_c = [x[(member, t)] for t in range(len(terms)) if (member, t) in x]
                    if not vars_c:
                        offerable_bundle = False
                        break
                    taken_m = model.NewBoolVar(f"bun_{g['name']}_{member}")
                    model.Add(sum(vars_c) == taken_m)
                    member_flags.append(taken_m)
                if not offerable_bundle or not member_flags:
                    continue
                flag = model.NewBoolVar(f"bundle_{g['name']}_{'_'.join(members)}")
                model.AddMinEquality(flag, member_flags)
                opt_vars.append(flag)
            if len(opt_vars) < need:
                diagnosis = (
                    f"Infeasible: group {g['name']!r} needs {need} more but only {len(opt_vars)} "
                    f"options are offerable in the horizon"
                )
                return SolveResult(False, [], options.objective, diagnosis, times,
                                   {"terms": terms})
            model.Add(sum(opt_vars) >= need)

        # Prerequisites (flat list = AND; trees supported)
        relaxed_prereqs: list[str] = []
        for code in pool:
            tree = prereqs_as_tree(catalog.get(code, {}).get("prereqs"))
            if tree is None:
                continue
            for t in range(len(terms)):
                if (code, t) not in x:
                    continue
                ok = _prereq_ok_exprs(model, tree, x, t, done, pool, catalog, relaxed_prereqs)
                model.Add(ok == 1).OnlyEnforceIf(x[(code, t)])

        # Time conflicts within a term
        for t, label in enumerate(terms):
            season = rules.parse_term(label)[1]
            codes_t = [c for c in pool if (c, t) in x]
            for i, a in enumerate(codes_t):
                for b in codes_t[i + 1:]:
                    if _courses_overlap(offerings, a, b, season):
                        model.AddBoolOr([x[(a, t)].Not(), x[(b, t)].Not()])

        # Credits per term + electives
        # elective_credits[t] in 0..max_per_term (sum of placeholder credits)
        elective = []
        term_credit_vars = []
        soft_min_penalties = []
        limits = config.workload()
        max_term = limits["max_per_term"]
        max_summer = limits["max_summer"]
        min_term = limits["min_per_term"]
        n_placeholders = limits["placeholders_per_term"]
        placeholder_cap = limits["elective_max"]

        for t, label in enumerate(terms):
            season = rules.parse_term(label)[1]
            cap = max_summer if season == "Summer" else max_term
            if options.term_caps and label in options.term_caps:
                cap = max(0, min(cap, int(options.term_caps[label])))
            placeholders = [
                model.NewIntVar(0, min(placeholder_cap, cap), f"elective_{t}_{i}")
                for i in range(n_placeholders)
            ]
            elective.append(placeholders)
            course_creds = []
            for c in pool:
                if (c, t) not in x:
                    continue
                cr = config.course_amount(catalog[c])
                # contrib = cr if x else 0
                contrib = model.NewIntVar(0, cr, f"cr_{c}_{t}")
                model.Add(contrib == cr).OnlyEnforceIf(x[(c, t)])
                model.Add(contrib == 0).OnlyEnforceIf(x[(c, t)].Not())
                course_creds.append(contrib)
            total = model.NewIntVar(0, cap, f"total_{t}")
            model.Add(total == sum(list(course_creds) + list(placeholders)))
            term_credit_vars.append(total)

            # Hard max already via domain. Soft/hard min for non-summer:
            # Final term exemption depends on which term is last *non-empty* — circular.
            # Approach: enforce min for all non-summer terms that have any course OR elective,
            # except we allow the global last term index to be under min.
            # Better: introduce is_used[t] and last_used; min applies when used and not last_used.
            pass

        is_used = []
        for t, label in enumerate(terms):
            season = rules.parse_term(label)[1]
            u = model.NewBoolVar(f"used_{t}")
            # used if any course or elective credits > 0
            course_lits = [x[(c, t)] for c in pool if (c, t) in x]
            # elective > 0
            e_pos = model.NewBoolVar(f"epos_{t}")
            placeholders = elective[t]
            model.Add(sum(placeholders) >= 1).OnlyEnforceIf(e_pos)
            model.Add(sum(placeholders) == 0).OnlyEnforceIf(e_pos.Not())
            if course_lits:
                model.AddMaxEquality(u, course_lits + [e_pos])
            else:
                model.Add(u == e_pos)
            is_used.append(u)

        # last used term index
        last_idx = model.NewIntVar(0, len(terms) - 1, "last_idx")
        for t in range(len(terms)):
            # if used[t], last_idx >= t
            model.Add(last_idx >= t).OnlyEnforceIf(is_used[t])
        # last_idx <= t OR some used after t... ensure last_idx is exactly max used
        # For each t: last_idx == t => used[t] and not used[t+1..]
        # Simpler approach: last_idx = max_t (t * used[t]) via:
        weighted = []
        for t in range(len(terms)):
            wt = model.NewIntVar(0, t, f"wlast_{t}")
            model.Add(wt == t).OnlyEnforceIf(is_used[t])
            model.Add(wt == 0).OnlyEnforceIf(is_used[t].Not())
            weighted.append(wt)
        model.AddMaxEquality(last_idx, weighted)

        # Min credits: for non-summer, if used and not last → >= min (hard or soft)
        for t, label in enumerate(terms):
            season = rules.parse_term(label)[1]
            if season == "Summer":
                continue
            is_last = model.NewBoolVar(f"is_last_{t}")
            model.Add(last_idx == t).OnlyEnforceIf(is_last)
            model.Add(last_idx != t).OnlyEnforceIf(is_last.Not())
            enforce = model.NewBoolVar(f"enforce_min_{t}")
            # enforce <=> used AND NOT is_last
            model.AddBoolAnd([is_used[t], is_last.Not()]).OnlyEnforceIf(enforce)
            model.AddBoolOr([is_used[t].Not(), is_last, enforce])
            if options.allow_soft_min_credits:
                # penalty if enforce and total < min
                below = model.NewBoolVar(f"below_min_{t}")
                model.Add(term_credit_vars[t] < min_term).OnlyEnforceIf(below)
                model.Add(term_credit_vars[t] >= min_term).OnlyEnforceIf(below.Not())
                # only care when enforce
                bad = model.NewBoolVar(f"softmin_bad_{t}")
                model.AddBoolAnd([enforce, below]).OnlyEnforceIf(bad)
                model.AddBoolOr([enforce.Not(), below.Not(), bad])
                soft_min_penalties.append(bad)
            else:
                model.Add(term_credit_vars[t] >= min_term).OnlyEnforceIf(enforce)

        # Total credits: match validate_plan accounting.
        # credits_after = sum_c max(already_credits[c], catalog[c] if scheduled) + electives
        # Incremental when scheduling = max(0, catalog_credits - already_credits).
        # Retakes (passed_below_min) already carry credits in `earned`, so add 0 more.
        all_course_creds = []
        for c in pool:
            cr = config.course_amount(catalog[c])
            already = int(states.get(c, {}).get("credits", 0) or 0)
            incremental = max(0, cr - already)
            scheduled = model.NewBoolVar(f"sched_{c}")
            vars_c = [x[(c, t)] for t in range(len(terms)) if (c, t) in x]
            if vars_c:
                model.AddMaxEquality(scheduled, vars_c)
            else:
                model.Add(scheduled == 0)
            contrib = model.NewIntVar(0, max(incremental, 0), f"totcr_{c}")
            model.Add(contrib == incremental).OnlyEnforceIf(scheduled)
            model.Add(contrib == 0).OnlyEnforceIf(scheduled.Not())
            all_course_creds.append(contrib)
        total_elective = model.NewIntVar(0, max_elective_credits, "total_elective")
        model.Add(total_elective == sum(ph for group in elective for ph in group))
        planned_sum = model.NewIntVar(0, max(4000, needed_total + max_elective_credits), "planned_sum")
        model.Add(planned_sum == sum(all_course_creds) + total_elective)
        model.Add(planned_sum + earned >= needed_total)
        budget_units = sum(int(b.get("units") or 0) for b in major.get("unit_budgets") or [])
        if budget_units:
            model.Add(total_elective >= budget_units)

        # Avoid scheduling nothing at all if credit gap and requirements exist
        local_gap = max(0, needed_total - earned)
        if missing_required or any(g["still_needed"] > 0 for g in progress["groups"]) or local_gap > 0:
            model.Add(sum(is_used) >= 1)

        # No-good cuts: each new plan's course-term assignment must differ from every
        # previous plan by at least min_assignment_distance (symmetric difference).
        min_dist = options.min_assignment_distance
        if min_dist is None:
            min_dist = config.min_plan_assignment_distance()
        min_dist = max(1, int(min_dist))
        for sig in forbidden_signatures:
            sig_set = set(sig)
            constant = 0
            diffs = []
            for code, t_idx in sig_set:
                var = x.get((code, t_idx))
                if var is None:
                    constant += 1
                else:
                    diffs.append(var.Not())
            for key, var in x.items():
                if key not in sig_set:
                    diffs.append(var)
            remaining = min_dist - constant
            if remaining <= 0:
                continue
            if not diffs:
                model.Add(1 == 0)
            else:
                model.Add(sum(diffs) >= remaining)

        # Objectives. Preferences use lexicographic goal programming.
        # fastest and balanced stay a single weighted solve.
        friday_bools = _friday_bools(x, pool, offerings, terms)
        if options.friday_hard:
            for var in friday_bools:
                model.Add(var == 0)
        windows = [window for window in (_normalize_window(raw) for raw in (options.avoid_windows or ())) if window]
        hard_windows = [window for window in windows if window["hard"]]
        soft_windows = [window for window in windows if not window["hard"]]
        if hard_windows:
            for var in _window_bools(x, pool, offerings, terms, hard_windows):
                model.Add(var == 0)
        window_bools = _window_bools(x, pool, offerings, terms, soft_windows)
        if options.graduate_by:
            cutoff = _last_index_on_or_before(terms, options.graduate_by)
            if cutoff is None:
                model.Add(last_idx < 0)
            else:
                model.Add(last_idx <= cutoff)

        goal_meta = None
        if _uses_goal_program(options):
            solver, status, goal_meta = _goal_program(
                model, options, terms, limits, last_idx, term_credit_vars,
                total_elective, soft_min_penalties, friday_bools, x, window_bools,
            )
        else:
            objective = options.objective
            obj_parts = []
            if objective == "balanced":
                max_load = model.NewIntVar(0, limits["max_per_term"], "max_load")
                for t in range(len(terms)):
                    model.Add(max_load >= term_credit_vars[t])
                # Graduation term first (on time outranks soft goals), then the heaviest
                # term, then extra elective units. max_load * 100 <= 5400 < 10000.
                obj_parts.extend([last_idx * 10000, max_load * 100, total_elective])
            else:  # fastest
                obj_parts.append(last_idx * 1000)
                obj_parts.append(total_elective)
                if friday_bools and options.avoid_friday and not options.friday_hard:
                    obj_parts.append(5 * sum(friday_bools))
                if window_bools:
                    obj_parts.append(20 * sum(window_bools))
            if soft_min_penalties:
                obj_parts.append(50 * sum(soft_min_penalties))
            model.Minimize(sum(obj_parts) if obj_parts else last_idx)
            solver = cp_model.CpSolver()
            solver.parameters.max_time_in_seconds = options.time_limit_s
            _configure_solver(solver)
            status = solver.Solve(model)
        elapsed = time.perf_counter() - t0
        times.append(elapsed)

        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if alt_idx == 0:
                diagnosis = _diagnose_infeasible(
                    pool, missing_required, progress, offerings, terms, catalog, done
                )
                return SolveResult(False, [], options.objective, diagnosis, times,
                                   {"terms": terms, "status": int(status),
                                    "relaxed_prereqs": relaxed_prereqs})
            diagnosis = (
                f"Requested {target_k} alternatives but only {len(plans)} distinct feasible "
                f"plan(s) under a minimum difference of {min_dist} course-term assignments "
                "(no-good cuts excluding previous solutions). Further search was infeasible."
            )
            break  # keep plans found so far

        plan, sig = _extract_plan(solver, x, elective, terms, pool, catalog)
        plans.append(plan)
        forbidden_signatures.append(sig)
        if goal_meta:
            goal_reports.append(goal_meta)

    distances = [
        assignment_distance(plans[i], plans[j])
        for i in range(len(plans)) for j in range(i + 1, len(plans))
    ]
    meta = {
        "terms": terms,
        "num_plans": len(plans),
        "requested_plans": target_k,
        "min_assignment_distance": min_dist if plans else config.min_plan_assignment_distance(),
        "pairwise_assignment_distances": distances,
        "relaxed_prereqs": relaxed_prereqs if plans else [],
    }
    if goal_reports:
        meta["goal_reports"] = goal_reports
        meta["goals"] = goal_reports[0].get("goals") or []
        meta["hard_constraints"] = goal_reports[0].get("hard_constraints") or []
        meta["fastest_finish_term"] = goal_reports[0].get("fastest_finish_term")
        meta["graduation_delay_terms"] = goal_reports[0].get("graduation_delay_terms")
    if not plans:
        return SolveResult(False, [], options.objective,
                           diagnosis or "No plan extracted", times, meta)
    return SolveResult(True, plans, options.objective, diagnosis, times, meta)


def _uses_goal_program(options: SolveOptions) -> bool:
    """Preferences, and any explicit soft goal, are solved lexicographically.

    `balanced` and plain `fastest` stay a single weighted objective so those
    paths keep their current plans. A light term or a soft Friday request still
    uses goal programming when it is set on top of fastest.
    """
    has_window = any(
        not (raw or {}).get("hard") for raw in (options.avoid_windows or ()) if isinstance(raw, dict)
    )
    has_soft = bool(options.light_term) or (
        options.avoid_friday and not options.friday_hard
    ) or options.prefer_max_credits is not None or has_window
    if options.objective == "preferences":
        return True
    return has_soft and options.objective != "balanced"


def _minutes(value) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
        return None
    hour, minute = int(value[:2]), int(value[3:])
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def _normalize_window(raw) -> dict | None:
    """One avoid-window spec, or None when the days or times are unusable."""
    if not isinstance(raw, dict):
        return None
    days = raw.get("days") or []
    if isinstance(days, str):
        days = [days]
    cleaned = []
    for day in days:
        name = str(day).strip()
        if name in rules._WEEKDAYS and name not in cleaned:
            cleaned.append(name)
    start = _minutes(str(raw.get("start") or ""))
    end = _minutes(str(raw.get("end") or ""))
    if not cleaned or start is None or end is None or end <= start:
        return None
    return {"days": set(cleaned), "start": start, "end": end, "hard": bool(raw.get("hard"))}


def _meeting_hits_window(meeting, window: dict) -> bool:
    """True when the class starts inside the window on one of its weekdays."""
    if not meeting:
        return False
    days, start, _end = meeting
    return bool(days & window["days"]) and window["start"] <= start < window["end"]


def _window_bools(x, pool, offerings, terms, windows: list[dict]) -> list:
    found = []
    if not windows:
        return found
    for t, label in enumerate(terms):
        season = rules.parse_term(label)[1]
        for code in pool:
            if (code, t) not in x:
                continue
            meeting = _meeting(offerings, code, season)
            if any(_meeting_hits_window(meeting, window) for window in windows):
                found.append(x[(code, t)])
    return found


def _window_hits(plan: list[dict], offerings: dict, windows: list[dict]) -> list[str]:
    found = []
    for term in plan or []:
        try:
            season = rules.parse_term(term.get("term") or "")[1]
        except ValueError:
            continue
        for course in term.get("courses") or []:
            code = str(course.get("code") or "")
            if code in rules.ELECTIVE_CODES:
                continue
            meeting = _meeting(offerings, code, season)
            if any(_meeting_hits_window(meeting, window) for window in windows):
                found.append(code)
    return found


def _friday_bools(x, pool, offerings, terms) -> list:
    found = []
    for t, label in enumerate(terms):
        season = rules.parse_term(label)[1]
        for code in pool:
            if (code, t) not in x:
                continue
            meeting = _meeting(offerings, code, season)
            if meeting and "Fri" in meeting[0]:
                found.append(x[(code, t)])
    return found


def _last_index_on_or_before(terms: list[str], label: str) -> int | None:
    try:
        cutoff = rules.term_key(label)
    except (ValueError, TypeError):
        return None
    chosen = None
    for index, term in enumerate(terms):
        try:
            if rules.term_key(term) <= cutoff:
                chosen = index
        except ValueError:
            continue
    return chosen


def _strength_weight(options: SolveOptions, name: str | None) -> int:
    weights = options.strength_weights or config.goal_strength_weights()
    key = name if name in weights else "medium"
    return int(weights.get(key, weights.get("medium", 8)))


def _strength_fraction(options: SolveOptions, name: str | None):
    fractions = options.strength_fractions or config.goal_strength_fractions()
    key = name if name in fractions else "medium"
    return fractions.get(key, fractions.get("medium", (2, 3)))


def relative_target(baseline: int, floor: int, fraction, step: int) -> int:
    """Close `fraction` of the gap from baseline down to floor, on a unit step.

    `fraction` is a (numerator, denominator) pair or a float in 0..1.
    """
    baseline = int(baseline)
    floor = int(floor)
    if floor > baseline:
        floor = baseline
    gap = baseline - floor
    if gap <= 0:
        return baseline
    if isinstance(fraction, (tuple, list)):
        numer, denom = int(fraction[0]), int(fraction[1])
    else:
        numer, denom = int(round(float(fraction) * 1000)), 1000
    if denom <= 0 or numer <= 0:
        return baseline
    if numer >= denom:
        return floor
    step = max(1, int(step))
    num = baseline * denom - numer * gap
    den = denom * step
    rounded = (num + den // 2) // den
    target = int(rounded) * step
    return max(floor, min(baseline, target))


def _norm_coeff(weight: int, gap: int) -> int:
    """Integer cost of one unit of deviation, normalized by the size of the gap."""
    gap = max(1, int(gap))
    return max(1, int(weight) * config.goal_norm_base() // gap)


def _configure_solver(solver) -> None:
    """Search one plan at a time from a fixed seed.

    Several workers race and can return different optimal plans. A soft window
    target is a fraction of whichever plan comes back, so the same request
    sometimes kept 11-411 and sometimes replaced it with 16-385.
    """
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 1


def _run_phase(model, seconds: float, hint_solver=None, hint_vars=None):
    if hint_solver is not None and hint_vars:
        model.Proto().clear_solution_hint()
        for var in hint_vars:
            model.AddHint(var, int(hint_solver.Value(var)))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, float(seconds))
    _configure_solver(solver)
    status = solver.Solve(model)
    return solver, status


def _phase_ok(status) -> bool:
    return status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def _goal_program(
    model, options, terms, limits, last_idx, term_credit_vars, total_elective,
    soft_min_penalties, friday_bools, x, window_bools=None,
):
    """Lexicographic solve: on-time graduation, then soft goals, then tie-breakers.

    Hard constraints are already posted on `model`. A goal with priority
    `above_graduation` may use up to `allow_delay_terms` extra terms (default 1)
    and is optimized before graduation is pulled back in.
    """
    base_w = config.goal_preferred_base_weight() if options.preferred_base_weight is None else int(options.preferred_base_weight)
    limit = options.time_limit_s
    hint_vars = list(x.values())
    step = config.goal_unit_granularity()

    light_index = None
    if options.light_term:
        for index, label in enumerate(terms):
            if label == options.light_term:
                light_index = index
                break

    track_friday = bool(options.avoid_friday) and not options.friday_hard and bool(friday_bools)
    pref_level = limits["preferred_per_term"] if options.prefer_max_credits is None else int(options.prefer_max_credits)
    # Preferred-load pressure on every term except the light term, so the light
    # target is not pulled back up to the usual load.
    pref_over_vars = []
    for index in range(len(terms)):
        if index == light_index:
            continue
        over = model.NewIntVar(0, limits["max_per_term"], f"pref_over_{index}")
        model.Add(over >= term_credit_vars[index] - int(pref_level))
        pref_over_vars.append(over)
    # Same pressure including the light term, used only to read the baseline.
    baseline_overs = []
    if light_index is not None or track_friday:
        for index in range(len(terms)):
            over = model.NewIntVar(0, limits["max_per_term"], f"base_over_{index}")
            model.Add(over >= term_credit_vars[index] - int(pref_level))
            baseline_overs.append(over)

    phase1 = last_idx * 1000
    if soft_min_penalties:
        phase1 = phase1 + 50 * sum(soft_min_penalties)
    model.Minimize(phase1)
    solver, status = _run_phase(model, limit)
    if not _phase_ok(status):
        return solver, status, None
    fastest_idx = int(solver.Value(last_idx))
    best = solver

    def _above(priority: str | None) -> bool:
        return priority == "above_graduation"

    above_light = light_index is not None and _above(options.light_priority)
    above_friday = track_friday and _above(options.friday_priority)
    above_pref = bool(pref_over_vars) and options.prefer_max_credits is not None and _above(options.prefer_priority)
    delay = 0
    if above_light or above_friday or above_pref:
        delay = int(options.allow_delay_terms) if int(options.allow_delay_terms or 0) > 0 else 1
    delay = max(0, min(delay, max(0, len(terms) - 1 - fastest_idx)))
    model.Add(last_idx <= fastest_idx + delay)

    # Baseline: same objective with the light and Friday goals turned off, at the
    # fastest finish. Among minimum-overload plans, put the light term as close
    # as possible to the preferred load so the baseline does not depend on which
    # optimal distribution the search returns. One extra solve; nothing is locked.
    light_baseline = None
    light_floor = None
    light_target = None
    friday_baseline = 0
    friday_target = 0
    if baseline_overs:
        baseline_obj = last_idx * 100000 + sum(baseline_overs) * 100
        if light_index is not None:
            baseline_under = model.NewIntVar(0, int(pref_level), "baseline_under")
            model.Add(baseline_under >= int(pref_level) - term_credit_vars[light_index])
            baseline_obj = baseline_obj + baseline_overs[light_index] + baseline_under
        model.Minimize(baseline_obj)
        solver, status = _run_phase(model, limit, best, hint_vars)
        if _phase_ok(status):
            best = solver
        if light_index is not None:
            light_baseline = int(best.Value(term_credit_vars[light_index]))
            if options.light_max is not None:
                light_floor = int(options.light_max)
            elif light_index == fastest_idx:
                light_floor = 0
            else:
                light_floor = int(limits["min_per_term"])
            light_target = relative_target(
                light_baseline, light_floor,
                _strength_fraction(options, options.light_strength), step,
            )
        if track_friday:
            friday_baseline = sum(int(best.Value(var)) for var in friday_bools)
            friday_target = relative_target(
                friday_baseline, 0,
                _strength_fraction(options, options.friday_strength), 1,
            )

    light_dev = None
    light_under = None
    if light_index is not None and light_target is not None:
        light_dev = model.NewIntVar(0, limits["max_per_term"], "light_dev")
        model.Add(light_dev >= term_credit_vars[light_index] - int(light_target))
        light_under = model.NewIntVar(0, max(int(light_target), 0), "light_under")
        model.Add(light_under >= int(light_target) - term_credit_vars[light_index])
    window_bools = list(window_bools or [])
    window_dev = None
    window_baseline = 0
    window_target = 0
    if window_bools:
        # Hits that remain in every on-time plan. A single fastest plan is not
        # that number: 05-391 can sit on Tue/Thu afternoon or on Mon/Wed, and
        # counting the afternoon section made a medium request keep 11-411.
        model.Minimize(sum(window_bools))
        solver, status = _run_phase(model, limit, best, hint_vars)
        if _phase_ok(status):
            best = solver
        window_baseline = sum(int(best.Value(var)) for var in window_bools)
        window_target = relative_target(
            window_baseline, 0,
            _strength_fraction(options, options.window_strength), 1,
        )
        window_dev = model.NewIntVar(0, max(len(window_bools), 1), "window_dev")
        model.Add(window_dev >= sum(window_bools) - int(window_target))
    window_coeff = _norm_coeff(
        _strength_weight(options, options.window_strength), max(1, window_baseline),
    )

    friday_dev = None
    if track_friday:
        friday_dev = model.NewIntVar(0, max(len(friday_bools), 1), "friday_dev")
        model.Add(friday_dev >= sum(friday_bools) - int(friday_target))

    light_gap = max(1, int(light_baseline or 0) - int(light_floor or 0))
    light_coeff = _norm_coeff(_strength_weight(options, options.light_strength), light_gap)
    friday_coeff = _norm_coeff(
        _strength_weight(options, options.friday_strength), max(1, friday_baseline),
    )
    pref_gap = light_gap if light_index is not None else max(1, int(limits["preferred_per_term"]))
    pref_coeff = _norm_coeff(
        _strength_weight(options, options.prefer_strength) if options.prefer_max_credits is not None else base_w,
        pref_gap,
    )

    if above_light or above_friday or above_pref:
        parts = []
        if above_light and light_dev is not None:
            parts.append(light_dev * light_coeff)
        if above_friday and friday_dev is not None:
            parts.append(friday_dev * friday_coeff)
        if above_pref and pref_over_vars:
            parts.append(sum(pref_over_vars) * pref_coeff)
        if parts:
            model.Minimize(sum(parts))
            solver, status = _run_phase(model, limit, best, hint_vars)
            if _phase_ok(status):
                best = solver
                if above_light and light_dev is not None:
                    model.Add(light_dev <= int(best.Value(light_dev)))
                if above_friday and friday_dev is not None:
                    model.Add(friday_dev <= int(best.Value(friday_dev)))
                if above_pref and pref_over_vars:
                    model.Add(sum(pref_over_vars) <= int(best.Value(sum(pref_over_vars))))
        model.Minimize(last_idx)
        solver, status = _run_phase(model, limit, best, hint_vars)
        if _phase_ok(status):
            best = solver
        model.Add(last_idx == int(best.Value(last_idx)))

    soft_parts = []
    if light_dev is not None and not above_light:
        soft_parts.append(light_dev * light_coeff)
    if friday_dev is not None and not above_friday:
        soft_parts.append(friday_dev * friday_coeff)
    if window_dev is not None:
        soft_parts.append(window_dev * window_coeff)
    if pref_over_vars and not above_pref:
        soft_parts.append(sum(pref_over_vars) * pref_coeff)
    if soft_parts:
        model.Minimize(sum(soft_parts))
        solver, status = _run_phase(model, limit, best, hint_vars)
        if _phase_ok(status):
            best = solver
            model.Add(sum(soft_parts) <= int(round(best.ObjectiveValue())))

    tie = total_elective * 1000
    if light_under is not None:
        tie = tie + light_under
    if soft_min_penalties:
        tie = tie + sum(soft_min_penalties) * 5000
    model.Minimize(tie)
    solver, status = _run_phase(model, limit, best, hint_vars)
    if _phase_ok(status):
        best = solver

    report = _goal_report(
        best, options, terms, limits, last_idx, term_credit_vars, fastest_idx,
        light_index, light_baseline, light_floor, light_target, light_dev,
        friday_bools, track_friday, friday_baseline, friday_target,
        pref_level, pref_over_vars, delay,
    )
    return best, cp_model.FEASIBLE, report


def _goal_report(
    solver, options, terms, limits, last_idx, term_credit_vars, fastest_idx,
    light_index, light_baseline, light_floor, light_target, light_dev,
    friday_bools, track_friday, friday_baseline, friday_target,
    pref_target, pref_over_vars, delay,
) -> dict:
    unit = limits["name"]
    final_idx = int(solver.Value(last_idx))
    delay_used = max(0, final_idx - fastest_idx)
    hard = []
    if options.term_caps:
        for term, cap in options.term_caps.items():
            hard.append({"kind": "term_cap", "term": term, "max": int(cap), "unit": unit})
    if options.friday_hard:
        hard.append({"kind": "avoid_friday", "hard": True})
    if options.graduate_by:
        hard.append({"kind": "graduate_by", "term": options.graduate_by})

    goals = []
    if options.light_term:
        strength = options.light_strength or "medium"
        priority = "above_graduation" if options.light_priority == "above_graduation" else "default"
        if light_index is None:
            goals.append({
                "kind": "light_term",
                "term": options.light_term,
                "strength": strength,
                "priority": priority,
                "target": light_target,
                "achieved": None,
                "deviation": None,
                "unit": unit,
                "met": False,
                "reason": "That term is outside the planning horizon.",
            })
        else:
            achieved = int(solver.Value(term_credit_vars[light_index]))
            target = int(light_target if light_target is not None else achieved)
            deviation = max(0, achieved - target)
            reason = None
            note = None
            if deviation > 0 and delay == 0:
                reason = "lighter would require an extra term"
            elif deviation > 0:
                reason = "Not met even with the allowed extra term (prerequisites, offerings, or a hard cap)."
            elif delay_used > 0:
                note = (
                    f"Used {delay_used} extra term(s) past the fastest finish, "
                    "which the request explicitly allowed."
                )
            entry = {
                "kind": "light_term",
                "term": options.light_term,
                "strength": strength,
                "priority": priority,
                "baseline": light_baseline,
                "floor": light_floor,
                "target": target,
                "achieved": achieved,
                "deviation": deviation,
                "unit": unit,
                "met": deviation == 0,
                "reason": reason,
            }
            if note:
                entry["note"] = note
            goals.append(entry)

    if track_friday or (options.avoid_friday and not options.friday_hard):
        achieved = sum(int(solver.Value(var)) for var in friday_bools) if friday_bools else 0
        target = int(friday_target)
        deviation = max(0, achieved - target)
        reason = None
        note = None
        if deviation > 0 and delay == 0:
            reason = "Removing more Friday meetings would require an extra term or a section that is not offered."
        elif deviation > 0:
            reason = "Not met even with the allowed extra term."
        elif delay_used > 0 and options.friday_priority == "above_graduation":
            note = (
                f"Used {delay_used} extra term(s) past the fastest finish, "
                "which the request explicitly allowed."
            )
        entry = {
            "kind": "avoid_friday",
            "strength": options.friday_strength or "medium",
            "priority": "above_graduation" if options.friday_priority == "above_graduation" else "default",
            "baseline": friday_baseline,
            "floor": 0,
            "target": target,
            "achieved": achieved,
            "deviation": deviation,
            "unit": "friday_courses",
            "met": deviation == 0,
            "reason": reason,
        }
        if note:
            entry["note"] = note
        goals.append(entry)

    if options.prefer_max_credits is not None:
        achieved = int(solver.Value(sum(pref_over_vars))) if pref_over_vars else 0
        goals.append({
            "kind": "preferred_load",
            "strength": options.prefer_strength or "medium",
            "priority": "above_graduation" if options.prefer_priority == "above_graduation" else "default",
            "target": int(pref_target),
            "achieved": achieved,
            "deviation": achieved,
            "unit": unit,
            "met": achieved == 0,
            "reason": None if achieved == 0 else "Some terms stay above the preferred load so a higher-priority goal can be met.",
        })

    return {
        "goals": goals,
        "hard_constraints": hard,
        "fastest_term_index": fastest_idx,
        "fastest_finish_term": terms[fastest_idx],
        "finish_term_index": final_idx,
        "finish_term": terms[final_idx],
        "graduation_delay_terms": delay_used,
        "delay_allowed": delay,
    }


def _extract_plan(solver, x, elective, terms, pool, catalog):
    plan = []
    sig = set()
    for t, label in enumerate(terms):
        courses = []
        for c in pool:
            if (c, t) in x and solver.Value(x[(c, t)]) == 1:
                info = catalog.get(c) or {}
                amount = config.course_amount(info) if info else 0
                item = {"code": c, "credits": amount}
                if config.uses_units() and info.get("units") is not None:
                    item["units"] = int(info["units"])
                elif config.uses_units():
                    item["units"] = amount
                courses.append(item)
                sig.add((c, t))
        for amount in elective[t]:
            value = int(solver.Value(amount))
            if value <= 0:
                continue
            item = {"code": ELECTIVE, "credits": value}
            if config.uses_units():
                item["units"] = value
            courses.append(item)
        if courses:
            plan.append({"term": label, "courses": courses})
    return plan, sig


def _diagnose_infeasible(pool, missing_required, progress, offerings, terms, catalog, done):
    parts = []
    seasons_available = {rules.parse_term(t)[1] for t in terms}
    for code in missing_required:
        off = offerings.get(code, {}).get("terms", [])
        if not off:
            parts.append(f"{code} has no offerings")
        elif not set(off) & seasons_available:
            parts.append(f"{code} offered only in {off}, but horizon seasons are {sorted(seasons_available)}")
        elif code not in pool:
            parts.append(f"{code} not in candidate pool")
        else:
            # check if any term slot exists
            ok = False
            for label in terms:
                season = rules.parse_term(label)[1]
                if season in off and _slot_ok(offerings, code, season):
                    ok = True
            if not ok:
                parts.append(f"{code} has no dated meeting in horizon")
        # prereq chain length rough check
        tree = prereqs_as_tree(catalog.get(code, {}).get("prereqs"))
        for leaf in iter_prereq_leaves(tree):
            if leaf not in done and leaf not in missing_required and leaf not in pool:
                # leaf must also be scheduled — if it's required it'll be in missing; else problem
                if leaf in catalog and leaf not in done:
                    # might be ok if leaf is earlier in required
                    pass
    for g in progress["groups"]:
        if g["still_needed"] <= 0:
            continue
        offerable = 0
        for opt in g["options_remaining"]:
            off = offerings.get(opt, {}).get("terms", [])
            if set(off) & seasons_available:
                offerable += 1
        if offerable < g["still_needed"]:
            parts.append(
                f"group {g['name']!r} needs {g['still_needed']} but only {offerable} options "
                f"match horizon seasons"
            )
    # Long chain estimate
    if len(terms) < 4 and missing_required:
        parts.append(f"horizon only {len(terms)} terms; long prereq chains may need more")
    if not parts:
        parts.append(
            "CP-SAT found no feasible assignment (likely time-conflict packing, "
            "credit caps, or prereq ordering within the horizon). Try more terms or summers."
        )
    return "Infeasible: " + "; ".join(parts[:8])


# --- convenience for demos ---
def plan_for_student_username(username: str, major_name: str | None = None,
                              options: SolveOptions | None = None) -> SolveResult:
    """Load demo student by username via data_access and solve."""
    import data_access as da
    with da._connect() as conn:
        row = conn.execute(
            "SELECT id, intended_major FROM students WHERE username = ? COLLATE NOCASE",
            (username,),
        ).fetchone()
    if row is None:
        raise LookupError(username)
    student_id, intended = row["id"], row["intended_major"]
    major_name = major_name or intended
    majors = da.load_majors()
    if major_name not in majors:
        raise KeyError(major_name)
    transcript = da.get_transcript(student_id)
    return solve_schedule(
        transcript,
        majors[major_name],
        da.load_catalog(),
        da.load_offerings(),
        rules.planning_start_term(transcript),
        options,
    )
