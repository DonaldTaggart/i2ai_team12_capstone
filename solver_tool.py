"""Tool wrapper for the CP-SAT solver.

The model turns natural-language preferences into these parameters, calls
solve_schedule, and explains the result. This module does not call an LLM.
"""
from __future__ import annotations

import re
from typing import Any

import config
import data_access as da
import rules
from solver import SolveOptions, solve_schedule
from student_copy import explain_infeasible, plain_planner_note

_FRIDAY_RE = re.compile(r"\b(?:no|avoid(?:ing)?|without|not)\b(?:\W+\w+){0,4}\W+fridays?\b|\bno fridays?\b", re.I)
_DAY_TOKEN = r"(?:mon(?:day)?s?|tue(?:s|sday)?s?|wed(?:nesday)?s?|thu(?:r|rs|rsday)?s?|fri(?:day)?s?)"
_WINDOW_RE = re.compile(
    rf"\b(?:avoid|no|without|never)\b.{{0,50}}?\b({_DAY_TOKEN}(?:\s*(?:/|,|or|and)\s*{_DAY_TOKEN})*)\b"
    rf".{{0,24}}?\b(morning|afternoon|evening)s?\b",
    re.I,
)
_WINDOW_HARD_RE = re.compile(r"\b(?:must not|must avoid|never|at all|absolutely)\b", re.I)
_DAY_NAMES = {
    "mon": "Mon", "monday": "Mon", "mondays": "Mon",
    "tue": "Tue", "tues": "Tue", "tuesday": "Tue", "tuesdays": "Tue",
    "wed": "Wed", "wednesday": "Wed", "wednesdays": "Wed",
    "thu": "Thu", "thur": "Thu", "thurs": "Thu", "thursday": "Thu", "thursdays": "Thu",
    "fri": "Fri", "friday": "Fri", "fridays": "Fri",
}
_WINDOW_HOURS = {
    "morning": ("08:00", "12:00"),
    "afternoon": ("12:00", "17:00"),
    "evening": ("17:00", "22:00"),
}
_EARLY_RE = re.compile(r"\b(?:graduate|graduating|graduation)\b.{0,24}\bearly\b|\bearly graduation\b", re.I)
_LIGHTER_RE = re.compile(r"\blighter\b|\blight(?:er|est)?\b|\blight\b", re.I)
_EXPLICIT_TERM_RE = re.compile(r"\b(spring|summer|fall)\s+(20\d{2})\b", re.I)
_RELATIVE_TERM_RE = re.compile(
    r"\b(freshman|first[- ]year|sophomore|junior|senior)\s+(spring|summer|fall)\b",
    re.I,
)
_NEXT_THIS_RE = re.compile(r"\b(next|this|following)\s+(spring|summer|fall)\b", re.I)
_CAP_RE = re.compile(
    r"\b(?:max(?:imum)?|at most|no more than|cap(?:ped)?(?:\s+at)?)\s+(\d+)\s*(?:units?|credits?|cr)?"
    r"\s+(?:in|during|for)\s+"
    r"((?:freshman|first[- ]year|sophomore|junior|senior|next|this|following)\s+(?:spring|summer|fall)"
    r"|(?:spring|summer|fall)\s+20\d{2})",
    re.I,
)
_EVERY_CAP_RE = re.compile(
    r"\b(?:cap(?:ped)?(?:\s+at)?|max(?:imum)?|at most|no more than)\s+(?:every|each)\s+"
    r"(?:term|semester)\s+(?:at\s+|to\s+)?(\d+)"
    r"|\b(?:cap|max(?:imum)?)\s+(\d+)\s*(?:units?|credits?|cr)?\s+(?:every|each)\s+(?:term|semester)",
    re.I,
)
_GRAD_BY_RE = re.compile(
    r"\b(?:must\s+)?graduate by\s+((?:freshman|first[- ]year|sophomore|junior|senior|next|this|following)\s+"
    r"(?:spring|summer|fall)|(?:spring|summer|fall)\s+20\d{2})",
    re.I,
)
_HIGH_RE = re.compile(
    r"\b(?:really need|definitely|as light as possible|very important|strongly|i need)\b",
    re.I,
)
_LOW_RE = re.compile(
    r"\b(?:a bit|a little|slightly|if possible|if you can|preferably)\b",
    re.I,
)
_FRIDAY_HARD_RE = re.compile(
    r"\bno fridays?(?:\s+classes?)?\s+at all\b|"
    r"\b(?:never|absolutely no|must not have|no)\s+fridays?\b.{0,24}\b(?:at all|ever)\b|"
    r"\b(?:must|never|absolutely)\b(?:\W+\w+){0,5}\W+fridays?\b",
    re.I,
)
_DELAY_TRADEOFF_RE = re.compile(
    r"rather graduate(?: a| one)? term later|"
    r"graduate(?:ing)? (?:a |one |an )?term later|"
    r"extra (?:term|semester)|"
    r"later than (?:have |having )?(?:a )?heavy|"
    r"even if (?:it|that) means .{0,40}later|"
    r"worth (?:an extra|graduating later)|"
    r"delay graduation|"
    r"take(?: an)? extra term|"
    r"rather .{0,40}later than",
    re.I,
)
_ON_TIME_FIRST_RE = re.compile(
    r"on time matters more|"
    r"graduating on time matters|"
    r"rather (?:graduate|finish) on time|"
    r"matters more than avoiding|"
    r"more important than avoiding",
    re.I,
)
_DELAY_COUNT_RE = re.compile(
    r"\b(one|two|three|a|an|\d+)\s+(?:extra\s+)?(?:terms?|semesters?)\b",
    re.I,
)
_STANDINGS = ("freshman", "sophomore", "junior", "senior")
_STANDING_OFFSET = {"freshman": 0, "first-year": 0, "first year": 0, "sophomore": 1, "junior": 2, "senior": 3}

def solve_schedule_schema() -> dict:
    """Schema for one model call. The student id is checked against the session."""
    unit = config.workload()["name"]
    return {
        "type": "function",
        "function": {
            "name": "solve_schedule",
            "description": (
                "Build the degree-plan alternatives with the constraint solver. Call this first, "
                "with the logged-in student id and the student's preferences. The solver already "
                "reads the transcript, major, catalog, and offerings. Returns a short summary of "
                "each plan (course codes, workload, graduation term, validity). Preferences never "
                "override validation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "student_id": {
                        "type": "integer",
                        "description": "Logged-in student id from the user message. A different id is rejected.",
                    },
                    "objective": {
                        "type": "string",
                        "enum": ["fastest", "balanced", "preferences"],
                        "description": "fastest graduates sooner; balanced evens the load; preferences honors the fields below",
                    },
                    "num_plans": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 3,
                        "description": "How many distinct alternatives to return",
                    },
                    "include_summer": {"type": "boolean"},
                    "avoid_friday": {
                        "type": "boolean",
                        "description": "Soft goal: prefer sections that do not meet on Friday. Not a hard ban.",
                    },
                    "friday_hard": {
                        "type": "boolean",
                        "description": (
                            "Hard constraint: forbid Friday meetings. Use only for 'no Friday classes at all', "
                            "'must', or 'never'. If that is infeasible, the solver minimizes the Friday count "
                            "and says whether the count actually fell."
                        ),
                    },
                    "friday_strength": {
                        "type": "string",
                        "enum": ["low", "medium", "high"],
                        "description": "Strength of a soft avoid-Friday goal. Default medium. Ignored when friday_hard is true.",
                    },
                    "avoid_windows": {
                        "type": "array",
                        "description": (
                            "Soft or hard weekday and time-of-day avoidance. A class hits a window when it "
                            "meets on one of the days and starts in [start, end). Use part morning, afternoon, "
                            "or evening, or pass start and end as HH:MM. Set hard only for 'must', 'never', "
                            "or 'at all'. Example: avoid Tuesday/Thursday afternoons."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "days": {"type": "array", "items": {"type": "string"}},
                                "part": {"type": "string", "enum": ["morning", "afternoon", "evening"]},
                                "start": {"type": "string"},
                                "end": {"type": "string"},
                                "hard": {"type": "boolean"},
                            },
                        },
                    },
                    "friday_priority": {
                        "type": "string",
                        "enum": ["default", "above_graduation"],
                        "description": (
                            "Leave 'default'. Set 'above_graduation' only when the student explicitly says they "
                            "would graduate later to avoid Fridays."
                        ),
                    },
                    "light_term": {
                        "type": "string",
                        "description": (
                            "Soft goal: term to keep light. The server sets the target from that term's usual load and the full-time minimum; do not pass a number. Pass a relative label "
                            "such as 'junior spring' or 'next fall', or an absolute label copied from the term "
                            "list ('Spring 2028'). The server resolves relative labels. Do not guess the year."
                        ),
                    },
                    "light_strength": {
                        "type": "string",
                        "enum": ["low", "medium", "high"],
                        "description": (
                            "Strength of the light-term goal. 'a bit' or 'if possible' is low, a plain 'lighter' "
                            "is medium, 'really need' or 'definitely' is high. Default medium. Do not pass a number."
                        ),
                    },
                    "light_priority": {
                        "type": "string",
                        "enum": ["default", "above_graduation"],
                        "description": (
                            "Leave 'default'. Set 'above_graduation' only when the student explicitly trades "
                            "graduation for this goal, for example 'I'd rather graduate a term later than have "
                            "a heavy junior spring'."
                        ),
                    },
                    "allow_delay_terms": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 3,
                        "description": (
                            "How many terms past the fastest finish a goal with priority above_graduation may cost. "
                            "Default 1 when that priority is set. Do not set this unless the student explicitly "
                            "accepts a later graduation. It cannot reorder any other priority."
                        ),
                    },
                    "term_caps": {
                        "type": "object",
                        "additionalProperties": {"type": "integer"},
                        "description": (
                            f"Hard maximum {unit} for specific terms. Keys are absolute labels ('Spring 2028') "
                            "or relative labels ('junior spring', 'next fall'). Values are the max for that term only. "
                            f"Use this when the student says 'max N {unit} in <term>'. This is not a soft load target."
                        ),
                    },
                    "prefer_max_credits": {
                        "type": "integer",
                        "description": (
                            f"Soft target for every term, in {unit}, near the usual load. "
                            "A single-term maximum belongs in term_caps, not here."
                        ),
                    },
                    "prefer_strength": {
                        "type": "string",
                        "enum": ["low", "medium", "high"],
                        "description": "Strength of the soft preferred-load goal. Default medium.",
                    },
                    "graduate_by": {
                        "type": "string",
                        "description": (
                            "Hard constraint: finish on or before this term. Relative labels are resolved. "
                            "Use for 'must graduate by <term>'."
                        ),
                    },
                    "goals": {
                        "type": "array",
                        "description": (
                            "Parsed preferences. Hard constraints outrank everything. Then on-time graduation, "
                            "then soft goals weighted by strength, then tie-breakers. That order is fixed. "
                            "Set priority to above_graduation on a goal only when the student explicitly trades "
                            "a later graduation for that goal."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "kind": {
                                    "type": "string",
                                    "enum": ["light_term", "avoid_friday", "avoid_window", "term_cap", "preferred_load", "graduate_by"],
                                },
                                "term": {"type": "string"},
                                "max": {"type": "integer"},
                                "target": {"type": "integer"},
                                "hard": {
                                    "type": "boolean",
                                    "description": "True for an explicit requirement. False for a soft goal.",
                                },
                                "strength": {"type": "string", "enum": ["low", "medium", "high"]},
                                "priority": {"type": "string", "enum": ["default", "above_graduation"]},
                                "allow_delay_terms": {"type": "integer"},
                            },
                        },
                    },
                    "preferences_text": {
                        "type": "string",
                        "description": (
                            "The student's preferences in their own words. The server resolves term labels. "
                            "A relative phrase overrides a guessed year. An explicit graduation trade-off in "
                            "this text is what allows priority above_graduation; without that phrase the flag is dropped."
                        ),
                    },
                },
                "required": ["preferences_text"],
            },
        },
    }


def _entry_year(transcript: list[dict], start_term: str) -> int:
    years = []
    for row in transcript:
        try:
            year, season = rules.parse_term(row["term"])
        except ValueError:
            continue
        years.append(year if season == "Fall" else year - 1)
    if years:
        return min(years)
    year, season = rules.parse_term(start_term)
    return year if season == "Fall" else year - 1


def _standing_offset(name: str) -> int:
    key = name.lower().replace(" ", "-")
    if key == "first-year":
        return 0
    return _STANDING_OFFSET.get(key, _STANDING_OFFSET.get(name.lower(), 0))


def _standing_term(entry: int, standing: str, season: str) -> str:
    """Fall of year 0 is freshman fall. Spring of that year is the following calendar year."""
    offset = _standing_offset(standing)
    season = season.capitalize()
    if season == "Fall":
        return f"Fall {entry + offset}"
    return f"{season} {entry + offset + 1}"


def _season_on_or_after(start_term: str, season: str, *, skip_if_same: bool) -> str:
    """First term of `season` at or after `start_term`.

    When the start term is already that season and skip_if_same is set, use the next year.
    'this fall' does not skip. 'next fall' skips when planning already starts in the fall.
    """
    year, start_season = rules.parse_term(start_term)
    season = season.capitalize()
    if start_season == season and not skip_if_same:
        return f"{season} {year}"
    cursor = start_term
    if start_season == season and skip_if_same:
        cursor = rules.next_term(start_term)
    for _ in range(6):
        cursor_year, cursor_season = rules.parse_term(cursor)
        if cursor_season == season and rules.term_key(cursor) >= rules.term_key(start_term):
            if skip_if_same and cursor == start_term:
                cursor = rules.next_term(cursor)
                continue
            return f"{season} {cursor_year}"
        cursor = rules.next_term(cursor, include_summer=True)
    return f"{season} {year + 1}"


def resolve_term_label(text: str, transcript: list[dict] | None, start_term: str) -> str | None:
    """Resolve one term phrase: 'junior spring', 'next fall', or 'Spring 2028'."""
    raw = (text or "").strip()
    if not raw:
        return None
    entry = _entry_year(transcript or [], start_term)
    standing = _RELATIVE_TERM_RE.search(raw)
    if standing:
        return _standing_term(entry, standing.group(1), standing.group(2))
    pointer = _NEXT_THIS_RE.search(raw)
    if pointer:
        kind, season = pointer.group(1).lower(), pointer.group(2)
        skip = kind in {"next", "following"}
        return _season_on_or_after(start_term, season, skip_if_same=skip)
    explicit = _EXPLICIT_TERM_RE.search(raw)
    if explicit:
        return f"{explicit.group(1).capitalize()} {explicit.group(2)}"
    return None


def resolve_light_term(text: str, transcript: list[dict], start_term: str) -> str | None:
    """Map a light-term request onto an absolute term.

    A standing or next/this phrase wins over a calendar year in the same sentence,
    so 'junior spring' is not replaced by a guessed year.
    """
    relative = _RELATIVE_TERM_RE.search(text or "") or _NEXT_THIS_RE.search(text or "")
    if relative:
        return resolve_term_label(relative.group(0), transcript, start_term)
    return resolve_term_label(text or "", transcript, start_term)


def term_guide(transcript: list[dict], start_term: str, count: int = 8) -> list[tuple[str, str]]:
    """Upcoming fall/spring terms at or after the planning start, with class-year labels."""
    entry = _entry_year(transcript, start_term)
    start_key = rules.term_key(start_term)
    rows: list[tuple[str, str]] = []
    for offset in range(6):
        standing = _STANDINGS[offset] if offset < len(_STANDINGS) else f"year {offset + 1}"
        for season, year in (("Fall", entry + offset), ("Spring", entry + offset + 1)):
            label = f"{season} {year}"
            if rules.term_key(label) < start_key:
                continue
            rows.append((label, f"{standing} {season.lower()}"))
            if len(rows) >= count:
                return rows
    return rows


def format_term_guide(transcript: list[dict], start_term: str) -> str:
    entry = _entry_year(transcript, start_term)
    lines = [
        f"Planning start: {start_term}.",
        f"Class standing is counted from Fall {entry} as freshman fall.",
        "Upcoming terms, with the labels the solver accepts:",
    ]
    for label, name in term_guide(transcript, start_term):
        lines.append(f"- {label} = {name}")
    lines.append(
        "Pass these words for a relative request ('junior spring', 'next fall', 'this spring'). "
        "The server turns them into a term. Do not calculate the year yourself."
    )
    return "\n".join(lines)


def _upcoming_fall_spring(start_term: str, count: int = 8) -> list[str]:
    labels: list[str] = []
    cur = start_term
    for _ in range(count * 3 + 4):
        try:
            season = rules.parse_term(cur)[1]
        except ValueError:
            break
        if season != "Summer":
            labels.append(cur)
            if len(labels) >= count:
                break
        cur = rules.next_term(cur, include_summer=False)
    return labels


def _caps_from_text(text: str, transcript: list[dict], start_term: str) -> dict[str, int]:
    caps: dict[str, int] = {}
    for match in _CAP_RE.finditer(text or ""):
        label = resolve_term_label(match.group(2), transcript, start_term)
        if label:
            caps[label] = int(match.group(1))
    every = _EVERY_CAP_RE.search(text or "")
    if every:
        amount = int(every.group(1) or every.group(2))
        for label in _upcoming_fall_spring(start_term):
            caps.setdefault(label, amount)
    return caps


def _resolved_caps(raw_caps, transcript: list[dict], start_term: str) -> dict[str, int]:
    if not isinstance(raw_caps, dict):
        return {}
    resolved: dict[str, int] = {}
    for key, value in raw_caps.items():
        if value is None:
            continue
        label = resolve_term_label(str(key), transcript, start_term)
        if label:
            resolved[label] = int(value)
    return resolved


def _strength_from_text(text: str) -> str:
    """Map wording onto a category. Numbers are never taken from the student or the model."""
    if _HIGH_RE.search(text or ""):
        return "high"
    if _LOW_RE.search(text or ""):
        return "low"
    return "medium"


def _delay_terms_from_text(text: str) -> int | None:
    """Extra terms the student explicitly offered, or None if they did not trade graduation off.

    'graduating on time matters more' does not grant a delay, even if Friday or load is mentioned.
    """
    raw = text or ""
    traded = _DELAY_TRADEOFF_RE.search(raw) is not None
    on_time_first = _ON_TIME_FIRST_RE.search(raw) is not None
    if not traded or on_time_first and not traded:
        return None
    if on_time_first and traded:
        # Both show up only in a mixed sentence. Keep the fixed order unless the
        # delay clause is the one the student actually chose.
        return None
    match = _DELAY_COUNT_RE.search(raw)
    words = {"one": 1, "a": 1, "an": 1, "two": 2, "three": 3}
    if not match:
        return 1
    token = match.group(1).lower()
    if token.isdigit():
        return max(1, min(3, int(token)))
    return words.get(token, 1)


def _tradeoff_kind(text: str) -> str | None:
    """Which soft goal the graduation trade-off applies to."""
    raw = text or ""
    mentions_friday = _FRIDAY_RE.search(raw) is not None
    mentions_light = _LIGHTER_RE.search(raw) is not None or re.search(r"\bheavy\b", raw, re.I) is not None
    if mentions_light and not mentions_friday:
        return "light"
    if mentions_friday and not mentions_light:
        return "friday"
    if mentions_light:
        return "light"
    if mentions_friday:
        return "friday"
    return "light"


def _window_days(text: str) -> list[str]:
    found = []
    for token in re.findall(_DAY_TOKEN, text or "", re.I):
        name = _DAY_NAMES.get(token.lower())
        if name and name not in found:
            found.append(name)
    return found


def _window_from_goal(goal: dict) -> dict | None:
    part = str(goal.get("part") or "").lower()
    start, end = _WINDOW_HOURS.get(part, (goal.get("start"), goal.get("end")))
    days = _window_days(" ".join(goal.get("days") or [])) if isinstance(goal.get("days"), list) else _window_days(str(goal.get("days") or ""))
    if not days and isinstance(goal.get("days"), list):
        days = []
        for day in goal["days"]:
            name = _DAY_NAMES.get(str(day).lower(), str(day) if str(day) in {"Mon", "Tue", "Wed", "Thu", "Fri"} else "")
            if name and name not in days:
                days.append(name)
    if not days and not goal.get("days") and start and end:
        # "No classes before 10am" names no days: it applies to every weekday.
        days = ["Mon", "Tue", "Wed", "Thu", "Fri"]
    if not days or not start or not end:
        return None
    return {"days": days, "start": start, "end": end, "hard": bool(goal.get("hard"))}


def _window_from_text(text: str) -> dict | None:
    match = _WINDOW_RE.search(text or "")
    if not match:
        return None
    days = _window_days(match.group(1))
    start, end = _WINDOW_HOURS[match.group(2).lower()]
    if not days:
        return None
    return {
        "days": days,
        "start": start,
        "end": end,
        "hard": bool(_WINDOW_HARD_RE.search(text or "")),
    }


def _apply_goal(merged: dict, goal: dict, transcript: list[dict], start_term: str) -> None:
    """Copy one structured goal onto the flat solver fields."""
    if not isinstance(goal, dict):
        return
    kind = str(goal.get("kind") or "")
    hard = bool(goal.get("hard"))
    strength = goal.get("strength") if goal.get("strength") in {"low", "medium", "high"} else None
    priority = goal.get("priority") if goal.get("priority") in {"default", "above_graduation"} else None
    term = resolve_term_label(str(goal.get("term") or ""), transcript, start_term) if goal.get("term") else None
    if kind == "light_term" and term:
        merged["light_term"] = term
        merged.setdefault("objective", "preferences")
        if strength:
            merged["light_strength"] = strength
        if priority:
            merged["light_priority"] = priority
    elif kind == "avoid_friday":
        merged.setdefault("objective", "preferences")
        if hard:
            merged["friday_hard"] = True
            merged["avoid_friday"] = True
        else:
            merged["avoid_friday"] = True
            if strength:
                merged["friday_strength"] = strength
            if priority:
                merged["friday_priority"] = priority
    elif kind == "avoid_window":
        window = _window_from_goal(goal)
        if window:
            merged.setdefault("avoid_windows", [])
            merged["avoid_windows"].append(window)
            merged.setdefault("objective", "preferences")
            if strength:
                merged["window_strength"] = strength
    elif kind == "term_cap" and term and goal.get("max") is not None:
        caps = dict(merged.get("term_caps") or {})
        caps[term] = int(goal["max"])
        merged["term_caps"] = caps
        merged.setdefault("objective", "preferences")
    elif kind == "preferred_load":
        merged.setdefault("objective", "preferences")
        if goal.get("target") is not None:
            merged["prefer_max_credits"] = int(goal["target"])
        elif "prefer_max_credits" not in merged:
            merged["prefer_max_credits"] = config.workload()["preferred_per_term"]
        if strength:
            merged["prefer_strength"] = strength
        if priority:
            merged["prefer_priority"] = priority
    elif kind == "graduate_by" and term:
        merged["graduate_by"] = term
        merged.setdefault("objective", "preferences")
    if priority == "above_graduation":
        delay = goal.get("allow_delay_terms")
        merged["allow_delay_terms"] = int(delay) if delay else int(merged.get("allow_delay_terms") or 1)
        merged["allow_delay_terms"] = max(1, min(3, int(merged["allow_delay_terms"])))


def _apply_tradeoff(merged: dict, text: str | None) -> None:
    """Honor a later graduation only when the student's words explicitly trade it off."""
    delay = _delay_terms_from_text(text or "")
    if delay is None:
        merged.pop("allow_delay_terms", None)
        for key in ("light_priority", "friday_priority", "prefer_priority"):
            if merged.get(key) == "above_graduation":
                merged[key] = "default"
        return
    kind = _tradeoff_kind(text or "")
    merged["allow_delay_terms"] = delay
    merged.setdefault("objective", "preferences")
    if kind == "friday":
        merged["friday_priority"] = "above_graduation"
        merged["avoid_friday"] = True
    else:
        merged["light_priority"] = "above_graduation"


def preferences_from_text(text: str, transcript: list[dict] | None = None, start_term: str | None = None) -> dict:
    """Map a few plain-language preferences onto solver parameters.

    'no Friday classes' is a soft goal. 'no Friday classes at all' or 'must' is hard.
    'lighter junior spring' is a soft light-term goal. Strength comes from wording.
    'max N in <term>' is a hard cap. An explicit 'graduate a term later' trade-off
    is the only thing that may delay graduation.
    'graduate early' -> fastest objective and summer terms.
    """
    raw = text or ""
    low = raw.lower()
    prefs: dict[str, Any] = {}
    strength = _strength_from_text(raw)
    if _FRIDAY_RE.search(low):
        prefs["avoid_friday"] = True
        prefs["friday_strength"] = strength
        if _FRIDAY_HARD_RE.search(raw):
            prefs["friday_hard"] = True
        prefs.setdefault("objective", "preferences")
    window = _window_from_text(raw)
    if window:
        prefs["avoid_windows"] = [window]
        prefs["window_strength"] = strength
        prefs.setdefault("objective", "preferences")
    if _EARLY_RE.search(low):
        prefs["objective"] = "fastest"
        prefs["include_summer"] = True
    elif "balanced" in low:
        prefs.setdefault("objective", "balanced")
    wants_light = _LIGHTER_RE.search(low) or (
        re.search(r"\bheavy\b", low) and (_RELATIVE_TERM_RE.search(raw) or _EXPLICIT_TERM_RE.search(raw) or _NEXT_THIS_RE.search(raw))
    )
    if wants_light:
        prefs.setdefault("objective", "preferences")
        prefs["light_strength"] = strength
        light = resolve_light_term(raw, transcript or [], start_term or "Fall 2027")
        if light:
            prefs["light_term"] = light
    caps = _caps_from_text(raw, transcript or [], start_term or "Fall 2027")
    if caps:
        prefs["term_caps"] = caps
        prefs.setdefault("objective", "preferences")
    graduate_by = None if _EARLY_RE.search(low) else _GRAD_BY_RE.search(raw)
    if graduate_by:
        label = resolve_term_label(graduate_by.group(1), transcript or [], start_term or "Fall 2027")
        if label:
            prefs["graduate_by"] = label
            prefs.setdefault("objective", "preferences")
    _apply_tradeoff(prefs, raw)
    return prefs


def finalize_preferences(raw: dict | None, transcript: list[dict], start_term: str) -> dict:
    """Merge model arguments with phrases resolved from the student's words.

    A relative phrase in preferences_text ('junior spring', 'next fall') overrides an
    absolute light_term the model guessed. A 'max N in <term>' phrase becomes term_caps
    and overrides caps the model attached to a different year. Priority stays
    hard constraints, then on-time graduation, then soft goals, unless the text
    explicitly trades a later graduation. A model flag without that phrase is dropped.
    """
    raw = dict(raw or {})
    text = raw.pop("preferences_text", None)
    goals = raw.pop("goals", None)
    parsed = preferences_from_text(text, transcript, start_term) if text else {}
    explicit = {key: value for key, value in raw.items() if value is not None}
    merged = {**parsed, **explicit}
    if isinstance(goals, list):
        for goal in goals:
            _apply_goal(merged, goal, transcript, start_term)
        # Fields the model set explicitly still win over the goals array.
        for key, value in explicit.items():
            merged[key] = value
    if text and (_RELATIVE_TERM_RE.search(text) or _NEXT_THIS_RE.search(text)) and _LIGHTER_RE.search(text):
        light = resolve_light_term(text, transcript, start_term)
        if light:
            merged["light_term"] = light
            merged.setdefault("objective", "preferences")
    elif merged.get("light_term"):
        resolved = resolve_term_label(str(merged["light_term"]), transcript, start_term)
        if resolved:
            merged["light_term"] = resolved
    if merged.get("graduate_by"):
        resolved_by = resolve_term_label(str(merged["graduate_by"]), transcript, start_term)
        if resolved_by:
            merged["graduate_by"] = resolved_by
    text_caps = _caps_from_text(text or "", transcript, start_term)
    if text_caps:
        merged["term_caps"] = text_caps
    else:
        resolved_caps = _resolved_caps(merged.get("term_caps"), transcript, start_term)
        if resolved_caps:
            merged["term_caps"] = resolved_caps
        else:
            merged.pop("term_caps", None)
    if merged.get("avoid_windows"):
        normalized_windows = []
        raw_windows = merged.get("avoid_windows")
        if isinstance(raw_windows, dict):
            raw_windows = [raw_windows]
        if isinstance(raw_windows, (list, tuple)):
            for raw_window in raw_windows:
                if not isinstance(raw_window, dict):
                    continue
                norm = _window_from_goal(raw_window)
                if norm:
                    normalized_windows.append(norm)
                    if (
                        raw_window.get("strength") in {"low", "medium", "high"}
                        and "window_strength" not in merged
                    ):
                        merged["window_strength"] = raw_window["strength"]
        if normalized_windows:
            merged["avoid_windows"] = normalized_windows
            merged.setdefault("objective", "preferences")
        elif parsed.get("avoid_windows"):
            merged["avoid_windows"] = parsed["avoid_windows"]
        else:
            merged.pop("avoid_windows", None)
    _apply_tradeoff(merged, text)
    return merged


def solve_schedule_tool(ctx, preferences: dict | None = None) -> dict[str, Any]:
    """Run the solver for the student and major on the tool context."""
    preferences = dict(preferences or {})
    majors = da.load_majors()
    if ctx.major not in majors:
        raise ValueError(f"Unknown major {ctx.major!r}")
    transcript = da.get_transcript(ctx.student_id)
    catalog = da.load_catalog()
    offerings = da.load_offerings()
    start = rules.planning_start_term(transcript)
    merged = finalize_preferences(preferences, transcript, start)
    opts = SolveOptions(
        objective=str(merged.get("objective") or "fastest"),
        num_plans=int(merged.get("num_plans") or 2),
        include_summer=bool(merged.get("include_summer", False)),
        avoid_friday=bool(merged.get("avoid_friday", False)),
        friday_hard=bool(merged.get("friday_hard", False)),
        friday_strength=str(merged.get("friday_strength") or "medium"),
        friday_priority=str(merged.get("friday_priority") or "default"),
        avoid_windows=tuple(merged.get("avoid_windows") or ()),
        window_strength=str(merged.get("window_strength") or "medium"),
        light_term=merged.get("light_term"),
        light_strength=str(merged.get("light_strength") or "medium"),
        light_priority=str(merged.get("light_priority") or "default"),
        prefer_max_credits=merged.get("prefer_max_credits"),
        prefer_strength=str(merged.get("prefer_strength") or "medium"),
        prefer_priority=str(merged.get("prefer_priority") or "default"),
        allow_delay_terms=int(merged.get("allow_delay_terms") or 0),
        graduate_by=merged.get("graduate_by"),
        min_assignment_distance=merged.get("min_assignment_distance"),
        term_caps=merged.get("term_caps"),
    )
    result = solve_schedule(transcript, majors[ctx.major], catalog, offerings, start, opts)
    validated = []
    for plan in result.plans:
        validation = rules.validate_plan(
            plan, transcript, majors[ctx.major], catalog, offerings, start
        )
        validated.append({"terms": plan, "validation": validation})
    requested = result.meta.get("requested_plans", opts.num_plans)
    returned = len(result.plans)
    reports = result.meta.get("goal_reports") or []
    for index, item in enumerate(validated):
        report = reports[index] if index < len(reports) else None
        if not report:
            continue
        item["goals"] = report.get("goals") or []
        item["hard_constraints"] = report.get("hard_constraints") or []
        item["graduation_delay_terms"] = report.get("graduation_delay_terms")
        item["fastest_finish_term"] = report.get("fastest_finish_term")
    return {
        "feasible": result.feasible,
        "objective": result.objective,
        "diagnosis": result.diagnosis,
        "solve_times_s": result.solve_times_s,
        "schedules": validated,
        "requested_plans": requested,
        "returned_plans": returned,
        "distinct_note": result.diagnosis if returned < requested else None,
        "planner_notes": result.meta.get("planner_notes") or [],
        "friday_message": result.meta.get("friday_message"),
        "window_message": result.meta.get("window_message"),
        "avoid_window_met": result.meta.get("avoid_window_met"),
        "term_caps": opts.term_caps or {},
        "unit_name": result.meta.get("unit_name"),
        "meta": {
            key: result.meta.get(key)
            for key in (
                "missing_required", "retakes", "earned_credits", "credit_gap",
                "groups_still_needed", "relaxation", "min_assignment_distance",
                "pairwise_assignment_distances", "unit_budgets",
            )
            if key in result.meta
        },
    }


def _course_amount(course: dict, unit_name: str) -> int:
    if unit_name == "units" and course.get("units") is not None:
        return int(course["units"])
    return int(course.get("credits") or 0)


def compact_for_model(full: dict) -> dict:
    """Short solver payload for the model. Full term lists stay on ToolContext."""
    unit = full.get("unit_name") or config.workload()["name"]
    limits = config.workload()
    schedules = []
    for item in full.get("schedules") or []:
        validation = item.get("validation") or {}
        summary = validation.get("summary") or {}
        terms = []
        for term in item.get("terms") or []:
            courses = []
            for course in term.get("courses") or []:
                amount = _course_amount(course, unit)
                courses.append({"code": course.get("code"), unit: amount})
            terms.append({
                "term": term.get("term"),
                unit: sum(course[unit] for course in courses),
                "courses": courses,
            })
        warnings = list(validation.get("warnings") or [])
        errors = list(validation.get("errors") or [])
        schedules.append({
            "valid": bool(validation.get("valid")),
            "graduation": summary.get("projected_graduation_term"),
            "workload_after_plan": summary.get("workload_after_plan", summary.get("units_after_plan", summary.get("credits_after_plan"))),
            "workload_required": summary.get("workload_required", summary.get("units_required", summary.get("credits_required"))),
            "errors": errors[:6],
            "warnings": warnings[:6],
            "warning_count": len(warnings),
            "terms": terms,
            "goals": [
                {
                    "kind": goal.get("kind"),
                    "term": goal.get("term"),
                    "strength": goal.get("strength"),
                    "priority": goal.get("priority"),
                    "baseline": goal.get("baseline"),
                    "floor": goal.get("floor"),
                    "target": goal.get("target"),
                    "achieved": goal.get("achieved"),
                    "deviation": goal.get("deviation"),
                    "unit": goal.get("unit"),
                    "met": goal.get("met"),
                    "reason": None if not goal.get("reason") else str(goal.get("reason"))[:240],
                    "note": None if not goal.get("note") else str(goal.get("note"))[:240],
                }
                for goal in (item.get("goals") or [])[:6]
            ],
            "hard_constraints": (item.get("hard_constraints") or [])[:6],
            "graduation_delay_terms": item.get("graduation_delay_terms"),
            "fastest_finish_term": item.get("fastest_finish_term"),
        })
    notes = []
    for note in full.get("planner_notes") or []:
        text = plain_planner_note(str(note))
        if text:
            notes.append(text[:320])
        if len(notes) >= 4:
            break
    diagnosis = full.get("diagnosis")
    friday_message = full.get("friday_message")
    window_message = full.get("window_message")
    return {
        "feasible": full.get("feasible"),
        "objective": full.get("objective"),
        "unit_name": unit,
        "workload_limits": {
            "min_per_term": limits["min_per_term"],
            "max_per_term": limits["max_per_term"],
            "max_summer": limits["max_summer"],
            "preferred_per_term": limits["preferred_per_term"],
        },
        "requested_plans": full.get("requested_plans"),
        "returned_plans": full.get("returned_plans"),
        "diagnosis": None if diagnosis is None else str(diagnosis)[:500],
        "friday_message": None if not friday_message else str(friday_message)[:500],
        "window_message": None if not window_message else str(window_message)[:500],
        "distinct_note": full.get("distinct_note"),
        "planner_notes": notes,
        "schedules": schedules,
    }


def explain_if_infeasible(student_id: int, major_name: str, preferences_text: str) -> dict | None:
    """Run the solver on a hard request and return a student-facing explanation.

    Soft requests are left to the normal planner. A feasible hard request also
    returns None so the planner can still explain the schedule.
    """
    transcript = da.get_transcript(student_id)
    start = rules.planning_start_term(transcript)
    parsed = preferences_from_text(preferences_text or "", transcript, start)
    if not (parsed.get("graduate_by") or parsed.get("term_caps")):
        return None
    majors = da.load_majors()
    if major_name not in majors:
        return None
    opts = SolveOptions(
        objective=str(parsed.get("objective") or "preferences"),
        num_plans=1,
        include_summer=bool(parsed.get("include_summer", False)),
        avoid_friday=bool(parsed.get("avoid_friday", False)),
        friday_hard=bool(parsed.get("friday_hard", False)),
        friday_strength=str(parsed.get("friday_strength") or "medium"),
        light_term=parsed.get("light_term"),
        term_caps=parsed.get("term_caps"),
        graduate_by=parsed.get("graduate_by"),
        time_limit_s=5,
        skip_relaxations=True,
    )
    result = solve_schedule(
        transcript, majors[major_name], da.load_catalog(), da.load_offerings(), start, opts,
    )
    if result.feasible:
        return None
    return {
        "feasible": False,
        "error": "This request can't be scheduled as stated.",
        "infeasible": explain_infeasible(result.diagnosis, parsed),
    }
