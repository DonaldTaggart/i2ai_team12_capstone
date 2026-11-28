"""Plain-English text for the student and advisor pages.

The solver and the model keep their existing fields. This module only turns
those fields into short sentences and groups a checklist for the home dashboard.
"""
from __future__ import annotations

import re

import rules

_PREREQ_HINT = re.compile(
    r"\b(?:prereq(?:uisite)?s?|coreq(?:uisite)?s?|min\.?\s*grade)\b",
    re.I,
)
_JARGON_SENTENCE = re.compile(
    r"choice cue|diagnosis\s*(?:is|was|:)\s*(?:null|none|empty)|no-good cuts|"
    r"placeholder for open unit budgets",
    re.I,
)


def _norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower().rstrip(".")


def is_prereq_like(text: str | None, info: dict | None = None) -> bool:
    """True when `text` is a prerequisite formula rather than a course description."""
    raw = _norm(text)
    if not raw:
        return False
    info = info or {}
    prereq = _norm(info.get("prereq_text"))
    description = _norm(info.get("description"))
    if prereq and len(prereq) >= 8 and prereq in raw:
        return True
    if prereq and description and description == prereq and description in raw:
        return True
    if _PREREQ_HINT.search(raw) and not re.search(
        r"\b(?:skill|design|theory|writing|analysis of|student)\b", raw
    ):
        return True
    return False


def honest_learning_value(info: dict | None, major_name: str, code: str = "") -> str:
    """Short fallback when the catalog has no real description."""
    title = str((info or {}).get("title") or code or "This course").strip()
    return (
        f"Builds on {title} for the {major_name} major. "
        "The catalog has no separate description, so this is not a detailed learning outcome."
    )[:400]


def placement_reason(requirement: dict | None, code: str) -> str:
    """Why this course is in the plan, in the words a student or advisor can scan."""
    requirement = requirement or {}
    status = requirement.get("status")
    label = str(requirement.get("label") or "")
    parts = requirement.get("parts") if isinstance(requirement.get("parts"), list) else []
    if str(code).upper() in rules.ELECTIVE_CODES:
        if len(parts) > 1:
            names = ", ".join(
                str(part.get("label") or part.get("name") or "").strip()
                for part in parts if part.get("label") or part.get("name")
            )
            return (
                f"These units cover {names}. The solver reserved them and did not pick specific courses."
            )
        if status == "required":
            return (
                "This is a requirement, but not one specific course. "
                "The solver reserved these units; confirm the classes with your advisor."
            )
        return (
            "This is an elective left open for you. "
            "Use it for a course that fits your transcript and preferences."
        )
    if "prerequisite" in label.lower():
        return (
            "This is a requirement. You don't have a choice about taking it, "
            "because a later course depends on it."
        )
    if status == "required" and ":" in label:
        return (
            "This is one option in a required choice. "
            "The solver chose it for you because of your transcript and preferences."
        )
    if status == "required":
        return "This is a requirement. You don't have a choice about taking it."
    return "This is an elective the solver chose for you because of your transcript and preferences."


def sanitize_prose(text: str | None) -> str:
    """Drop solver-log sentences. Keep the rest of the model's explanation."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    raw = raw.replace(
        "Placeholder for open unit budgets; see planner notes for which rules these units stand in for.",
        "These units hold a place for a requirement that is not one specific course.",
    )
    sentences = re.split(r"(?<=[.!?])\s+", raw)
    kept = [sentence.strip() for sentence in sentences if sentence.strip() and not _JARGON_SENTENCE.search(sentence)]
    return " ".join(kept).strip()


def student_notes(notes) -> list[str]:
    cleaned = []
    seen = set()
    for note in notes or []:
        text = sanitize_prose(str(note))
        text = re.sub(r"\bchoice cue:\s*", "", text, flags=re.I).strip()
        text = text.replace("ELECTIVE placeholders", "open elective units")
        if not text or text in seen:
            continue
        seen.add(text)
        cleaned.append(text[:300])
    return cleaned[:8]


def student_warnings(warnings) -> list[str]:
    """One line for repeated 'not in the catalog' notes, then the other warnings."""
    missing: list[str] = []
    other: list[str] = []
    seen = set()
    for warning in warnings or []:
        text = str(warning).strip()
        match = re.search(
            r"prerequisite\s+([^,]+),\s+which is not in the catalog",
            text,
            re.I,
        )
        if match:
            code = match.group(1).strip()
            if code and code not in missing:
                missing.append(code)
            continue
        if text and text not in seen:
            seen.add(text)
            other.append(text)
    lines = []
    if missing:
        shown = ", ".join(missing[:8])
        extra = f" and {len(missing) - 8} more" if len(missing) > 8 else ""
        lines.append(
            "Some prerequisites are not in the course catalog, so they were not checked: "
            f"{shown}{extra}."
        )
    lines.extend(other)
    return lines


def plain_planner_note(text: str) -> str:
    cleaned = sanitize_prose(text)
    cleaned = re.sub(r"\bchoice cue:\s*", "", cleaned, flags=re.I)
    cleaned = cleaned.replace("ELECTIVE placeholders", "open elective units")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _bucket_for(name: str, section: str = "") -> str:
    text = f"{name} {section}".lower()
    if "elective" in text and "science and engineering" not in text:
        return "electives"
    university_bits = (
        "humanities", "social science", "natural science", "science and engineering",
        "general education", "gen ed", "ethics", "first year", "first-year", "core@cmu",
    )
    if any(bit in text for bit in university_bits):
        if "computer science" in text and "science and engineering" not in text:
            return "major"
        return "gen_ed"
    return "major"


def _tone(done: int, total: int, attention: bool = False) -> str:
    if attention:
        return "attention"
    if total <= 0:
        return "empty"
    if done >= total:
        return "complete"
    if done > 0:
        return "partial"
    return "empty"


def _clean_name(name: str) -> str:
    text = re.sub(r":\s*units\s*$", "", str(name or ""), flags=re.I).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:80] or "Requirement"


def progress_cards(checklist: dict, major: dict | None) -> list[dict]:
    """Four dashboard groups: required core, major choices, electives, and gen-ed."""
    major = major or {}
    cards = {
        "core": {
            "id": "core",
            "title": "Required core",
            "blurb": "Courses the major lists by name.",
            "rows": [],
        },
        "major": {
            "id": "major",
            "title": "Major choices",
            "blurb": "Pick the stated number from each list.",
            "rows": [],
        },
        "electives": {
            "id": "electives",
            "title": "Electives",
            "blurb": "Open lists and unit budgets inside the major.",
            "rows": [],
        },
        "gen_ed": {
            "id": "gen_ed",
            "title": "General education",
            "blurb": "University breadth that is not a single required course.",
            "rows": [],
        },
    }
    required = list(checklist.get("required") or [])
    done = sum(1 for item in required if item.get("status") == "fulfilled")
    in_progress = sum(1 for item in required if item.get("status") == "in_progress")
    attention = any(item.get("retake_needed") for item in required)
    cards["core"]["rows"].append({
        "label": "Required courses",
        "done": done,
        "in_progress": in_progress,
        "total": len(required),
        "note": f"{len(required) - done - in_progress} not started" if required else "None listed",
        "items": required,
        "tone": _tone(done, len(required), attention),
    })
    for group in checklist.get("groups") or []:
        bucket = _bucket_for(group.get("name") or "", group.get("section") or "")
        fulfilled = int(group.get("fulfilled") or 0)
        started = int(group.get("in_progress") or 0)
        choose = int(group.get("choose") or 0)
        option_count = len(group.get("items") or [])
        retake = any(item.get("retake_needed") for item in group.get("items") or [])
        cards[bucket]["rows"].append({
            "label": _clean_name(group.get("name") or "Choice"),
            "done": fulfilled,
            "in_progress": started,
            "total": choose,
            "note": f"Choose {choose} of {option_count}" if option_count else f"Choose {choose}",
            "items": group.get("items") or [],
            "tone": _tone(fulfilled, choose, retake),
        })
    for budget in major.get("unit_budgets") or []:
        units = int(budget.get("units") or 0)
        if units <= 0:
            continue
        name = _clean_name(budget.get("name") or "Open units")
        bucket = _bucket_for(name, budget.get("section") or "")
        if bucket == "major" and "elective" in name.lower():
            bucket = "electives"
        cards[bucket]["rows"].append({
            "label": name,
            "done": 0,
            "in_progress": 0,
            "total": units,
            "unit": "units",
            "note": f"{units} units reserved when a plan is built. Not a specific course.",
            "items": [],
            "tone": "empty",
        })
    ordered = []
    for key in ("core", "major", "electives", "gen_ed"):
        card = cards[key]
        rows = card["rows"]
        course_rows = [row for row in rows if row.get("unit") != "units"]
        if course_rows:
            done_sum = sum(row["done"] for row in course_rows)
            total_sum = sum(row["total"] for row in course_rows)
        else:
            done_sum = 0
            total_sum = sum(row["total"] for row in rows)
        card["done"] = done_sum
        card["total"] = total_sum
        card["tone"] = _tone(
            done_sum, total_sum,
            any(row.get("tone") == "attention" for row in rows),
        )
        ordered.append(card)
    return ordered


def explain_infeasible(diagnosis: str | None, preferences: dict | None) -> dict:
    """Friendly reasons and relaxations for a request the solver could not schedule."""
    preferences = preferences or {}
    reasons: list[str] = []
    suggestions: list[str] = []
    graduate_by = preferences.get("graduate_by")
    if graduate_by:
        reasons.append(f"Graduation is locked to {graduate_by} or earlier.")
        suggestions.append(f"Move the graduation deadline later than {graduate_by}, or drop it.")
    caps = preferences.get("term_caps") or {}
    if isinstance(caps, dict) and caps:
        values = sorted({int(value) for value in caps.values()})
        if len(values) == 1:
            reasons.append(f"Each capped term is limited to {values[0]}.")
        else:
            reasons.append("One or more terms have a hard unit cap.")
        if len(caps) > 1:
            suggestions.append("Raise the cap, or apply it to one term instead of every term.")
        else:
            suggestions.append("Raise that term's cap, or drop the cap and ask for a lighter term instead.")
    if preferences.get("friday_hard"):
        reasons.append("Friday meetings are forbidden, and some required courses only meet on Friday.")
        suggestions.append("Allow Friday for courses that have no other section.")
    friendly = _plain_diagnosis(diagnosis)
    if friendly:
        reasons.append(friendly)
    if not reasons:
        reasons.append("The degree requirements, offerings, and these limits cannot be met together.")
    if not suggestions:
        suggestions.append("Relax one hard limit and generate the plan again.")
    return {
        "summary": "This request can't be scheduled together with the degree requirements and the courses that are actually offered.",
        "reasons": reasons[:6],
        "suggestions": suggestions[:4],
    }


def _plain_diagnosis(diagnosis: str | None) -> str:
    text = str(diagnosis or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    if "cp-sat" in lowered or "credit caps" in lowered or "time-conflict" in lowered:
        return (
            "The optimizer found no schedule that satisfies the hard limits, "
            "prerequisites, and offerings together."
        )
    text = re.sub(r"^infeasible:\s*", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    if text and text[-1] not in ".!?":
        text += "."
    return text[:500]
