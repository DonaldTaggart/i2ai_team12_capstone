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


_CODE_RE = re.compile(r"\b(?:\d{2}-\d{3,4}|[A-Z]{2,}\d{3})\b")
_SCOPE_PREFIX_RE = re.compile(
    r"^(?:Major|University|Department)(?:\s+requirement)?\s*:\s*",
    re.I,
)


def clean_requirement_label(label: str | None) -> str:
    """Drop scrape leftovers such as a trailing ': Units'."""
    text = re.sub(r"\s+", " ", str(label or "")).strip()
    text = re.sub(r":\s*units\b", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" :")
    return text


def short_chip_label(label: str | None) -> str:
    """A chip that fits one line. The full label stays in the tooltip."""
    full = clean_requirement_label(label)
    if not full:
        return "Requirement"
    substitute = re.search(r"substitutes for\s+([A-Z0-9-]+)", full, re.I)
    if substitute:
        return f"Substitute for {substitute.group(1)}"
    name = _SCOPE_PREFIX_RE.sub("", full).strip()
    if not name or name.lower() in {"major", "university", "department", "requirement"}:
        scope = re.match(r"^(Major|University|Department)", full, re.I)
        return f"{scope.group(1).title()} requirement" if scope else "Requirement"
    name = re.sub(r"\s*\(min\.?\s*\d+\s*units?\)", "", name, flags=re.I)
    name = re.sub(r"\s*\([^)]*\)", "", name)
    name = re.sub(r"\s+from the following\b.*$", "", name, flags=re.I)
    name = re.sub(r"^(?:plus\s+)?(?:one|two|three|choose one)\s+(?:of\s+the\s+following\s+)?", "", name, flags=re.I)
    name = re.sub(r"\s+courses?$", "", name, flags=re.I)
    name = re.sub(r"general computer science electives", "CS electives", name, flags=re.I)
    name = name.strip(" :.-")
    if not name or name.lower() in {"course", "courses", "requirement"}:
        return "Required choice"
    if len(name) > 32:
        name = name[:31].rstrip() + "…"
    return name


def present_requirement(requirement: dict | None) -> dict:
    """Add a short chip label. The original label is kept for the tooltip."""
    requirement = requirement or {}
    requirement["full_label"] = clean_requirement_label(requirement.get("label"))
    requirement["short_label"] = short_chip_label(requirement.get("label"))
    parts = requirement.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, dict):
                continue
            part["full_label"] = clean_requirement_label(part.get("label"))
            part["short_label"] = short_chip_label(part.get("label"))
    return requirement


def short_prereqs(text: str | None) -> str:
    """Turn a catalog prerequisite formula into a short code list."""
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw:
        return ""
    tokens = re.findall(r"\b(?:\d{2}-\d{3,4}|[A-Z]{2,}\d{3})\b|\bor\b|\band\b", raw, re.I)
    groups: list[str] = []
    current: list[str] = []
    joining = "and"
    for token in tokens:
        lowered = token.lower()
        if lowered == "or":
            joining = "or"
            continue
        if lowered == "and":
            if current:
                groups.append(" or ".join(dict.fromkeys(current)) if joining == "or" else current[0])
                if joining != "or":
                    groups.extend(current[1:])
            current = []
            joining = "and"
            continue
        current.append(token)
    if current:
        groups.append(" or ".join(dict.fromkeys(current)) if joining == "or" else current[0])
        if joining != "or":
            groups.extend(current[1:])
    seen = []
    for group in groups:
        if group and group not in seen:
            seen.append(group)
    return ", ".join(seen)


_PREFIX_SUBJECT = {
    "02": "computational biology",
    "05": "human-computer interaction",
    "07": "artificial intelligence",
    "10": "machine learning",
    "11": "language technologies",
    "15": "computer science",
    "16": "robotics",
    "17": "software and societal systems",
    "21": "mathematics",
    "36": "statistics",
    "80": "philosophy",
    "85": "psychology",
}
_SUBSTITUTE_SUBJECT = {
    "21-259": "calculus",
    "21-241": "linear algebra",
    "21-127": "discrete mathematics",
    "15-151": "mathematical foundations for computer science",
    "15-122": "imperative programming",
}


def _subject_for_code(code: str) -> str:
    normalized = str(code or "").upper()
    if normalized in _SUBSTITUTE_SUBJECT:
        return _SUBSTITUTE_SUBJECT[normalized]
    prefix = normalized.split("-", 1)[0]
    return _PREFIX_SUBJECT.get(prefix, "this area")


def _title_topic(info: dict | None, code: str) -> str:
    """A short topic from the course title, or the department when the title is missing."""
    title = re.sub(r"\s+", " ", str((info or {}).get("title") or "")).strip(" .")
    title = re.sub(r"^(?:\d{2}-\d{3,4}|[A-Z]{2,}\d{3})\s*[:\-]\s*", "", title)
    if title and not is_prereq_like(title, info):
        if len(title) > 80:
            title = title[:79].rsplit(" ", 1)[0]
        topic = title.lower()
        return re.sub(r"\b(i{1,3}|iv|vi{0,3}|ix|xi{0,3}|x)$", lambda match: match.group(1).upper(), topic)
    return _subject_for_code(code)


def honest_learning_value(info: dict | None, major_name: str, code: str = "") -> str:
    """One generic line from the title or department. Never a prerequisite formula."""
    topic = _title_topic(info, code)
    if not topic or topic == "this area":
        return ""
    return f"Builds skills in {topic}."


def is_boilerplate_copy(text: str | None) -> bool:
    raw = (text or "").lower()
    return (
        "catalog has no separate description" in raw
        or "you don't have a choice" in raw
        or "confirm the classes with your advisor" in raw
        or "confirm the classes with an advisor" in raw
    )


def placement_reason(requirement: dict | None, code: str, major_name: str = "") -> str:
    """One specific sentence for why this course is in the plan."""
    requirement = requirement or {}
    status = requirement.get("status")
    label = str(requirement.get("label") or "")
    parts = requirement.get("parts") if isinstance(requirement.get("parts"), list) else []
    major = (major_name or "this major").strip()
    if str(code).upper() in rules.ELECTIVE_CODES:
        source = parts[0] if parts else {"label": label}
        pretty = short_chip_label(source.get("label") or label)
        if status == "required" or parts:
            sentence = f"Elective units reserved for your {pretty} requirement."
            if len(parts) > 1:
                also = short_chip_label(parts[1].get("label") or "")
                if also and also != pretty:
                    sentence += f" Part of the block also covers {also}."
            return sentence
        return "Open elective for a course that fits this plan."
    if "prerequisite" in label.lower():
        return "Needed before a later required course."
    substitute = re.search(r"substitutes for\s+([A-Z0-9-]+)", label, re.I)
    if substitute and status == "required":
        target = substitute.group(1).upper()
        return (
            f"Counts toward your {_subject_for_code(target)} requirement "
            f"(substitute for {target})."
        )
    pretty = short_chip_label(label)
    if status == "required" and ":" in label and pretty.lower() not in {"major requirement", "university requirement", "department requirement"}:
        return f"Chosen to fill your {pretty} requirement."
    if status == "required":
        return f"Required for the {major} core."
    return f"Chosen because it fits the {major} plan."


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


_INTERNAL_NOTE = re.compile(
    r"choice cue|OR-alternates|uncertain catalog|heuristic|rebuilt required|"
    r"others as designated|not an exhaustive list|no-good cuts|"
    r"listed in catalog|diagnosis\s*(?:is|was|:)\s*(?:null|none|empty)",
    re.I,
)
_CATALOG_DUMP = re.compile(
    r"\bELECTIVE\b|finite course list|do NOT count|consult with|exceptions:|\[\d{2}-"
)
_BUDGET_UNITS = re.compile(
    r"(?:open unit budget of|minimum)\s+(\d+)\s+units\b",
    re.I,
)
_NOTE_NAME = re.compile(r"^([^:\[]{3,80}):")
_MAX_STUDENT_NOTES = 3


def _advisory_key(name: str) -> str:
    text = (name or "").lower().replace("/", " and ").replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = re.sub(
        r"\b(?:units?|credits?|minimum|electives?|and|of|the|a|an)\b",
        " ",
        text,
    )
    return re.sub(r"\s+", " ", text).strip()


def _pretty_requirement_name(name: str) -> str:
    text = clean_requirement_label(name).replace("/", " and ").replace("&", " and ")
    text = re.sub(r"\s+", " ", text).strip(" .:-")
    first = text.split(" ", 1)[0].lower()
    if first in {"one", "two", "three", "four"} and text:
        text = text[0].lower() + text[1:]
    return text


def _is_fragment(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw.startswith("[") or raw.startswith("*"):
        return True
    if _INTERNAL_NOTE.search(raw):
        return True
    if raw.endswith(":") and not re.search(r"\d+\s+units\b", raw, re.I):
        return True
    return False


def _is_catalog_dump(text: str) -> bool:
    return bool(_CATALOG_DUMP.search(text or ""))


def _fit_sentence(text: str, limit: int = 180) -> str:
    """Shorten on a word boundary. Never end in the middle of a word."""
    words = re.sub(r"\s+", " ", text or "").strip().split(" ")
    words = [word for word in words if word]
    if not words:
        return ""
    kept: list[str] = []
    for word in words:
        candidate = " ".join(kept + [word])
        if len(candidate) > limit:
            break
        kept.append(word)
    if not kept:
        return ""
    sentence = " ".join(kept).rstrip(" ,;:-")
    if sentence and sentence[-1] not in ".!?":
        sentence += "."
    return sentence


def _parse_budget_note(text: str) -> tuple[str, int] | None:
    if _is_fragment(text):
        return None
    match = _BUDGET_UNITS.search(text)
    name_match = _NOTE_NAME.match(text.strip())
    if not match or not name_match:
        return None
    name = name_match.group(1).strip()
    if _is_fragment(name):
        return None
    return name, int(match.group(1))


def _advisory_sentence(name: str, units: int, unit_name: str) -> str:
    pretty = _pretty_requirement_name(name) or "open"
    unit_word = unit_name[:-1] if units == 1 and unit_name.endswith("s") else unit_name
    if re.search(r"\belectives?\b", pretty, re.I):
        lead = f"You still have {units} {unit_word} of {pretty} to choose"
    else:
        lead = f"You still have {units} {unit_word} of {pretty} electives to choose"
    return f"{lead}; these appear as open elective {unit_name}."


def _already_covered(text: str, seen_keys: set[str], seen_text: set[str]) -> bool:
    folded = _advisory_key(text)
    if _norm(text) in seen_text:
        return True
    return any(key and key in folded for key in seen_keys)


def student_notes(notes, unit_budgets=None, unit_name: str | None = None) -> list[str]:
    """At most three short advisories. Catalog fragments stay out of this list."""
    unit_name = unit_name or "units"
    found: dict[str, tuple[str, int]] = {}

    def consider(name: str, units) -> None:
        try:
            amount = int(units)
        except (TypeError, ValueError):
            return
        if amount <= 0 or not str(name or "").strip():
            return
        key = _advisory_key(name)
        if not key:
            return
        current = found.get(key)
        if current is None or amount > current[1]:
            found[key] = (str(name).strip(), amount)

    for budget in unit_budgets or []:
        if isinstance(budget, dict):
            consider(budget.get("name") or "", budget.get("units") or 0)

    freeform: list[str] = []
    seen_free: set[str] = set()
    for note in notes or []:
        text = sanitize_prose(str(note))
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"\bchoice cue:\s*", "", text, flags=re.I).strip()
        if not text:
            continue
        parsed = _parse_budget_note(text)
        if parsed:
            consider(*parsed)
            continue
        if _is_fragment(text) or _is_catalog_dump(text):
            continue
        cleaned = _fit_sentence(text)
        key = _norm(cleaned)
        if not cleaned or key in seen_free:
            continue
        seen_free.add(key)
        freeform.append(cleaned)

    ranked = sorted(found.values(), key=lambda item: (-item[1], _advisory_key(item[0])))
    advisories: list[str] = []
    seen_keys: set[str] = set()
    seen_text: set[str] = set()
    for name, amount in ranked:
        if len(advisories) >= _MAX_STUDENT_NOTES:
            break
        sentence = _advisory_sentence(name, amount, unit_name)
        seen_keys.add(_advisory_key(name))
        seen_text.add(_norm(sentence))
        advisories.append(sentence)
    for sentence in freeform:
        if len(advisories) >= _MAX_STUDENT_NOTES:
            break
        if _already_covered(sentence, seen_keys, seen_text):
            continue
        seen_text.add(_norm(sentence))
        advisories.append(sentence)
    return advisories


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
    text = clean_requirement_label(name)
    text = re.sub(r"\s*\([^)]*\)", "", text).strip()
    text = re.sub(r"\s+from the following\b.*$", "", text, flags=re.I)
    text = text.strip(" :.-")
    return text[:90] or "Requirement"


def _norm_label(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _count_text(done: int, total: int, unit: str | None) -> str:
    if unit == "units":
        return f"{done}/{total} units"
    return f"{done}/{total} courses"


def _dedupe_rows(rows: list[dict]) -> list[dict]:
    """One row per requirement name. A unit budget wins over a same-named course list."""
    kept: dict[str, dict] = {}
    order: list[str] = []
    for row in rows:
        key = _norm_label(row.get("detail") or row.get("label") or "")
        if key not in kept:
            kept[key] = row
            order.append(key)
            continue
        current = kept[key]
        incoming = row
        if incoming.get("unit") == "units" and current.get("unit") != "units":
            if current.get("items"):
                incoming["items"] = current["items"]
            if current.get("done"):
                incoming["note"] = (
                    f"{current['done']} listed course already finished. "
                    "The rest is an open slot: pick any course that fits this requirement."
                )
            kept[key] = incoming
        elif current.get("unit") == "units" and incoming.get("unit") != "units":
            if incoming.get("items"):
                current["items"] = incoming["items"]
            if incoming.get("done"):
                current["note"] = (
                    f"{incoming['done']} listed course already finished. "
                    "The rest is an open slot: pick any course that fits this requirement."
                )
    return [kept[key] for key in order]


def _header_count(rows: list[dict]) -> str:
    if not rows:
        return "—"
    kinds = {(row.get("unit") or "courses") for row in rows}
    if len(kinds) == 1:
        kind = next(iter(kinds))
        return _count_text(sum(row["done"] for row in rows), sum(row["total"] for row in rows), kind if kind == "units" else None)
    course = [row for row in rows if row.get("unit") != "units"]
    units = [row for row in rows if row.get("unit") == "units"]
    return (
        f"{_count_text(sum(row['done'] for row in course), sum(row['total'] for row in course), None)}"
        f" · {_count_text(sum(row['done'] for row in units), sum(row['total'] for row in units), 'units')}"
    )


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
        "count_text": _count_text(done, len(required), None),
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
        raw_name = group.get("name") or "Choice"
        label = short_chip_label(raw_name)
        cards[bucket]["rows"].append({
            "label": label,
            "detail": clean_requirement_label(raw_name),
            "done": fulfilled,
            "in_progress": started,
            "total": choose,
            "count_text": (
                f"{fulfilled}/{choose} of {option_count}"
                if option_count and option_count != choose
                else _count_text(fulfilled, choose, None)
            ),
            "note": f"Choose {choose} of {option_count}" if option_count else f"Choose {choose}",
            "items": group.get("items") or [],
            "tone": _tone(fulfilled, choose, retake),
        })
    for budget in major.get("unit_budgets") or []:
        units = int(budget.get("units") or 0)
        if units <= 0:
            continue
        name = short_chip_label(budget.get("name") or "Open units")
        bucket = _bucket_for(name, budget.get("section") or "")
        if bucket == "major" and "elective" in name.lower():
            bucket = "electives"
        cards[bucket]["rows"].append({
            "label": name,
            "detail": clean_requirement_label(budget.get("name") or name),
            "done": 0,
            "in_progress": 0,
            "total": units,
            "unit": "units",
            "count_text": _count_text(0, units, "units"),
            "note": "Open slot: pick any course that fits this requirement.",
            "items": [],
            "tone": "empty",
        })
    ordered = []
    for key in ("core", "major", "electives", "gen_ed"):
        card = cards[key]
        rows = _dedupe_rows(card["rows"])
        card["rows"] = rows
        course_rows = [row for row in rows if row.get("unit") != "units"]
        if course_rows:
            done_sum = sum(row["done"] for row in course_rows)
            total_sum = sum(row["total"] for row in course_rows)
        else:
            done_sum = sum(row["done"] for row in rows)
            total_sum = sum(row["total"] for row in rows)
        card["done"] = done_sum
        card["total"] = total_sum
        card["count_label"] = _header_count(rows)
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
