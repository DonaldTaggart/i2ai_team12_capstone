#!/usr/bin/env python3
"""
Scrape CMU Undergraduate Catalog major requirement pages into structured JSON
compatible with data/majors.json, plus units / notes / prereqs.

Reads cached HTML under ./raw/ (re-fetches if missing).
The checked-in copies used by the planner live in data/cmu/.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "raw"
RAW.mkdir(parents=True, exist_ok=True)

UA = "Mozilla/5.0 (compatible; research-bot/1.0; +educational CMU catalog scrape)"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA})

COURSE_CODE_RE = re.compile(r"\b(\d{2}-\d{3})\b")

MAJOR_PAGES = {
    "Artificial Intelligence": {
        "file": "ai-bs.html",
        "url": "https://coursecatalog.web.cmu.edu/schools-colleges/schoolofcomputerscience/artificialintelligence/artificial-intelligence-bs/",
        "degree": "B.S.",
        "school": "SCS",
        "total_units_default": 360,
    },
    "Computer Science": {
        "file": "cs-bs.html",
        "url": "https://coursecatalog.web.cmu.edu/schools-colleges/schoolofcomputerscience/undergraduatecomputerscience/computer-science-bs/",
        "degree": "B.S.",
        "school": "SCS",
        "total_units_default": 360,
    },
    "Statistics and Machine Learning": {
        "file": "statml-bs.html",
        "url": "https://coursecatalog.web.cmu.edu/schools-colleges/dietrichcollegeofhumanitiesandsocialsciences/departmentofstatistics/statistics-machine-learning-bs/",
        "degree": "B.S.",
        "school": "Dietrich / Statistics & Machine Learning",
        "total_units_default": 360,
    },
    "Information Systems": {
        "file": "is-bs.html",
        "url": "https://coursecatalog.web.cmu.edu/schools-colleges/dietrichcollegeofhumanitiesandsocialsciences/informationsystems/information-systems-bs/",
        "degree": "B.S.",
        "school": "Dietrich / Information Systems",
        "total_units_default": 360,
    },
}

COURSE_LISTING_FILES = [
    "cs-courses.html",
    "math-courses.html",
    "stat-courses.html",
    "psych-courses.html",
    "is-courses.html",
    "phil-courses.html",
]

SKIP_SECTION_RE = re.compile(
    r"(freshman|sophomore|junior|senior|sample|schedule|roadmap|"
    r"summary of degree|first-year|second-year|third-year|fourth-year)",
    re.I,
)

CHOOSE_N_RE = re.compile(
    r"(?i)\b(?:(?:complete|choose|select|plus|and)\s+)?(?P<n>one|1|two|2|three|3)\b"
    r".{0,60}?\b(?:of\s+the\s+following|from\s+the\s+following|electives?|courses?)"
)
ALL_RE = re.compile(r"\b(all of the following|complete all)\b", re.I)
OR_ROW_RE = re.compile(r"^\s*or\b", re.I)


def fetch(url: str, dest: Path, delay: float = 1.0) -> Path:
    if dest.exists() and dest.stat().st_size > 1000:
        return dest
    print(f"GET {url}")
    r = SESSION.get(url, timeout=60)
    r.raise_for_status()
    dest.write_bytes(r.content)
    time.sleep(delay)
    return dest


def norm_code(code: str) -> str:
    code = code.strip()
    if re.fullmatch(r"\d{5}", code):
        return f"{code[:2]}-{code[2:]}"
    m = COURSE_CODE_RE.search(code)
    return m.group(0) if m else code


def plain_code(code: str) -> str:
    return norm_code(code).replace("-", "")


def table_header_tds(table) -> str:
    parts = []
    for child in table.children:
        if getattr(child, "name", None) == "td":
            parts.append(child.get_text(" ", strip=True))
    return " ".join(parts).strip()


def section_heading(table) -> str:
    h = table.find_previous(["h2", "h3", "h4", "h5"])
    return h.get_text(" ", strip=True) if h else ""


def parse_units(text: str) -> int | None:
    m = re.search(r"(\d+)\s*$", text.strip())
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*units?", text, re.I)
    return int(m.group(1)) if m else None


def choose_from_text(text: str) -> int | None:
    if not text:
        return None
    if re.search(r"two of the major-intro", text, re.I):
        return None
    m = CHOOSE_N_RE.search(text)
    if not m:
        if re.search(r"(?i)\bmin\.?\s*\d+\s*units\b.*\bfrom the following\b", text):
            return 1
        return None
    n = m.group("n").lower()
    if n in {"three", "3"}:
        return 3
    if n in {"two", "2"}:
        return 2
    return 1


def is_all_of(text: str) -> bool:
    return bool(ALL_RE.search(text or ""))


def is_comment_row(tr) -> bool:
    """True when the row is instructional prose, not a primary course listing."""
    if tr.select_one("span.courselistcomment"):
        # Even if bubblelinks appear inside the comment, it's still a comment.
        return True
    tds = tr.find_all("td")
    if not tds:
        return True
    # colspan prose / header-inside-tbody
    if tds[0].has_attr("colspan"):
        txt = tds[0].get_text(" ", strip=True)
        if not re.match(r"^\d{2}-\d{3}\b", txt) and not OR_ROW_RE.match(txt):
            return True
    # "or 21-242 Matrix Theory" rows: first cell starts with or / is or-code
    first = tds[0].get_text(" ", strip=True)
    if OR_ROW_RE.match(first):
        return False  # handled as or-alternate, not comment
    return False


def parse_row(tr) -> dict | None:
    tds = tr.find_all("td")
    if not tds:
        return None

    raw_first = tds[0].get_text(" ", strip=True)

    if is_comment_row(tr):
        text = " ".join(td.get_text(" ", strip=True) for td in tds).strip()
        # strip trailing lone Units
        text = re.sub(r"\bUnits\s*$", "", text).strip()
        return {"type": "comment", "text": text} if text else None

    # OR-alternate row: "or 21-242 Matrix Theory"
    if OR_ROW_RE.match(raw_first):
        codes = COURSE_CODE_RE.findall(raw_first)
        if not codes:
            # code may be in a link in another td
            codes = [a.get_text(strip=True) for a in tr.select("a.bubblelink.code")]
        if codes:
            title = COURSE_CODE_RE.sub("", raw_first)
            title = re.sub(r"^\s*or\s*", "", title, flags=re.I).strip(" -:")
            return {
                "type": "or_alt",
                "codes": [norm_code(c) for c in codes],
                "title": title,
            }

    code_a = tr.select_one("td.codecol a.bubblelink.code") or tr.select_one(
        "a.bubblelink.code"
    )
    if not code_a:
        # might be "21-325 & 36-226 ..." without codecol class
        codes = COURSE_CODE_RE.findall(raw_first)
        if not codes:
            text = " ".join(td.get_text(" ", strip=True) for td in tds).strip()
            return {"type": "comment", "text": text} if text else None
        # AND-bundle in first cell
        title = ""
        units = None
        if len(tds) >= 2:
            title = tds[1].get_text(" ", strip=True) if len(tds) > 1 else ""
            units = parse_units(tds[-1].get_text(" ", strip=True))
        return {
            "type": "and_bundle",
            "codes": [norm_code(c) for c in codes],
            "title": title or raw_first,
            "units": units,
        }

    code = norm_code(code_a.get_text(strip=True))
    title = ""
    units = None
    for td in tds:
        classes = td.get("class") or []
        if "codecol" in classes:
            continue
        if "hourscol" in classes:
            units = parse_units(td.get_text(" ", strip=True))
        else:
            t = td.get_text(" ", strip=True)
            if t:
                title = t
    if units is None and tds:
        units = parse_units(tds[-1].get_text(" ", strip=True))

    # Title-encoded OR / substitute codes only when explicitly marked.
    # e.g. "Calculus ... or 21-266, or 21-268" or "if not offered, substitute 21-127"
    # Do NOT treat incidental mentions ("must take 15-112 before 15-122") as substitutes.
    title_alts = []
    for m in re.finditer(
        r"(?i)(?:\bor\b|substitutes?\s+)(?:[^0-9]{0,10})(\d{2}-\d{3})",
        title,
    ):
        alt = m.group(1)
        if alt != code and alt not in title_alts:
            title_alts.append(alt)
    # "21-325 & 36-226" style AND in title/code cell
    and_partners = []
    cell_text = tds[0].get_text(" ", strip=True)
    if "&" in cell_text:
        and_partners = [
            m.group(0)
            for m in COURSE_CODE_RE.finditer(cell_text)
            if m.group(0) != code
        ]

    if and_partners:
        return {
            "type": "and_bundle",
            "codes": [code] + and_partners,
            "title": title,
            "units": units,
        }

    return {
        "type": "course",
        "code": code,
        "title": title,
        "units": units,
        "or_in_title": title_alts,
    }


def should_skip_table(header: str, section: str) -> bool:
    blob = f"{header} {section}"
    if SKIP_SECTION_RE.search(section or ""):
        return True
    if header.strip().lower() in {"fall", "spring"}:
        return True
    if re.search(r"total number of units for the (major|degree)", header, re.I):
        return True
    return False


class MajorBuilder:
    def __init__(self, name: str, meta: dict):
        self.name = name
        self.meta = meta
        self.required: list[str] = []
        self.required_detail: list[dict] = []
        self.groups: list[dict] = []
        self.notes: list[str] = []
        self.uncertain: list[str] = []
        self.course_units: dict[str, int] = {}
        self.course_titles: dict[str, str] = {}
        self._last_required_code: str | None = None
        self._mode = "required"  # or "group"
        self._group_name = ""
        self._group_choose = 1
        self._group_options: list[Any] = []
        self._group_section = ""
        self._group_open = False
        self._group_rule = ""
        self._pending_sub_group = False

    def note(self, text: str):
        text = text.strip()
        if text and text not in self.notes:
            self.notes.append(text)

    def remember_course(self, code: str, title: str | None, units: int | None):
        if title:
            self.course_titles[code] = title
        if units is not None:
            self.course_units[code] = units

    def flush_group(self):
        if self._mode != "group":
            return
        if self._group_options or self._group_open:
            g = {
                "name": self._group_name or "Unnamed group",
                "choose": self._group_choose,
                "options": [],
                "section": self._group_section,
            }
            # options may be str codes or {"and": [...]} bundles
            seen = []
            for opt in self._group_options:
                key = json.dumps(opt, sort_keys=True) if isinstance(opt, dict) else opt
                if key in seen:
                    continue
                seen.append(key)
                if isinstance(opt, dict):
                    g.setdefault("bundle_options", []).append(opt)
                    # also flatten first code into options for simple consumers
                    if "and" in opt and opt["and"]:
                        g["options"].append(opt["and"][0])
                else:
                    g["options"].append(opt)
            if self._group_open:
                g["open_ended"] = True
                g["uncertain"] = True
                if self._group_rule:
                    g["rule_text"] = self._group_rule[:800]
            self.groups.append(g)
        self._group_options = []
        self._group_open = False
        self._group_rule = ""
        self._mode = "required"

    def start_group(self, name: str, choose: int, section: str, open_ended=False, rule=""):
        self.flush_group()
        self._pending_sub_group = False
        self._mode = "group"
        self._group_name = name[:160]
        self._group_choose = choose
        self._group_section = section
        self._group_options = []
        self._group_open = open_ended
        self._group_rule = rule
        self._last_required_code = None

    def add_required(self, code: str, title=None, units=None, section=""):
        if getattr(self, "_pending_sub_group", False):
            self.flush_group()
            self._pending_sub_group = False
        self.remember_course(code, title, units)
        if code not in self.required:
            self.required.append(code)
            self.required_detail.append(
                {"code": code, "title": title, "units": units, "section": section}
            )
        self._last_required_code = code

    def add_option(self, item: Any):
        self._group_options.append(item)
        if isinstance(item, str):
            self._last_required_code = item

    def add_or_to_last(self, codes: list[str], section: str):
        """Attach OR alternates to the previous required course or group option."""
        if self._mode == "group" and self._group_options:
            last = self._group_options[-1]
            base = last if isinstance(last, str) else (last.get("and") or [None])[0]
            for c in codes:
                self.add_option(c)
            self.note(f"[{section}] OR-alternates for {base}: {codes}")
            return
        if (
            self._mode == "group"
            and self._group_name.startswith("Choose one (substitutes for")
        ):
            for c in codes:
                self.add_option(c)
            return
        if self._last_required_code:
            base = self._last_required_code
            if base in self.required:
                self.required.remove(base)
                self.required_detail = [
                    d for d in self.required_detail if d["code"] != base
                ]
            self.start_group(
                f"Choose one (substitutes for {base})",
                1,
                section,
            )
            self.add_option(base)
            for c in codes:
                self.add_option(c)
            self._pending_sub_group = True

    def handle_comment(self, text: str, section: str):
        text = text.strip()
        if not text:
            return
        # Mid-table mode switches
        if is_all_of(text):
            self.flush_group()
            self.note(f"[{section}] {text}")
            return
        # "plus Modern Regression:" -> back to required list after a choice block
        if re.match(r"(?i)plus\s+\w+", text) and choose_from_text(text) is None:
            self.flush_group()
            self.note(f"[{section}] {text}")
            return
        ch = choose_from_text(text)
        if ch:
            # If this is an open elective description with no upcoming finite list,
            # still start a group; open_ended decided by caller after seeing rows.
            self.start_group(text, ch, section)
            self.note(f"[{section}] choice cue: {text[:200]}")
            return
        if re.search(
            r"others as designated|consult with|does NOT count|minimum of \d+ units|"
            r"free elective|requirements for this component|special note",
            text,
            re.I,
        ):
            self.note(f"[{section}] {text}")
            # If we were in an open electives group started by header, mark open
            if self._mode == "group" and not self._group_options:
                self._group_open = True
                self._group_rule = text
            return
        if text.upper() == "OR":
            return
        self.note(f"[{section}] {text}")

    def handle_row(self, row: dict, section: str):
        if row["type"] == "comment":
            self.handle_comment(row["text"], section)
            return
        if row["type"] == "or_alt":
            self.add_or_to_last(row["codes"], section)
            for c in row["codes"]:
                self.remember_course(c, row.get("title"), None)
            return
        if row["type"] == "and_bundle":
            codes = row["codes"]
            for c in codes:
                self.remember_course(c, row.get("title"), row.get("units"))
            bundle = {"and": codes}
            if self._mode == "group":
                self.add_option(bundle)
            else:
                # rare as required — note and require all
                self.note(f"[{section}] AND-bundle required/option: {codes}")
                for c in codes:
                    self.add_required(c, row.get("title"), row.get("units"), section)
            return
        # course
        code = row["code"]
        self.remember_course(code, row.get("title"), row.get("units"))
        if row.get("or_in_title"):
            # treat as choose-1 including self
            if self._mode == "group":
                self.add_option(code)
                for a in row["or_in_title"]:
                    self.add_option(a)
                    self.remember_course(a, None, None)
            else:
                self.start_group(
                    f"Choose one (title substitutes for {code})",
                    1,
                    section,
                )
                self.add_option(code)
                for a in row["or_in_title"]:
                    self.add_option(a)
                    self.remember_course(a, None, None)
                self.flush_group()
            return
        if self._mode == "group":
            self.add_option(code)
        else:
            self.add_required(code, row.get("title"), row.get("units"), section)


def parse_major_page(name: str, meta: dict) -> dict:
    path = RAW / meta["file"]
    fetch(meta["url"], path)
    soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "lxml")
    b = MajorBuilder(name, meta)

    tables = soup.select("table.sc_courselist") or soup.find_all("table")

    for table in tables:
        header = table_header_tds(table)
        section = section_heading(table)
        if should_skip_table(header, section):
            continue

        # Seed mode from header / nearby prose
        prev_p = table.find_previous("p")
        prev_text = prev_p.get_text(" ", strip=True) if prev_p else ""
        seed_text = header or ""
        # For headerless tables (StatML/IS/Cognitive), use section + previous paragraph
        if not header:
            seed_text = f"{section}. {prev_text[:300]}"

        ch = choose_from_text(header) or (
            choose_from_text(seed_text) if not header else None
        )
        if header and is_all_of(header):
            b.flush_group()
        elif ch:
            # open-ended if header describes electives without listing finite set later
            b.start_group(header or section, ch, section)
        elif not header and choose_from_text(prev_text):
            # e.g. AI Cognitive Studies paragraph says "one of the following"
            b.start_group(
                re.sub(r"\s+", " ", prev_text)[:160],
                choose_from_text(prev_text) or 1,
                section,
            )

        rows = [parse_row(tr) for tr in table.find_all("tr")]
        rows = [r for r in rows if r]

        if not rows:
            if header:
                b.note(f"[{section}] {header}")
            continue

        only_comments = all(r["type"] == "comment" for r in rows)
        if only_comments:
            text = " ".join(r["text"] for r in rows)
            if b._mode == "group":
                b._group_open = True
                b._group_rule = text
                b.note(f"[{section}] {header}: {text}" if header else f"[{section}] {text}")
                b.flush_group()
            else:
                b.note(f"[{section}] {header}: {text}" if header else f"[{section}] {text}")
                # Represent two-electives open rule
                if ch:
                    b.start_group(header or section, ch, section, open_ended=True, rule=text)
                    b.flush_group()
            continue

        for row in rows:
            b.handle_row(row, section)

        # End group at table boundary if this table was a pure choice list
        if ch and b._mode == "group":
            b.flush_group()

    b.flush_group()

    # StatML / IS post-corrections for known section patterns
    apply_section_heuristics(name, b, soup)

    page_text = soup.get_text(" ", strip=True)
    total_units = meta["total_units_default"]
    m = re.search(r"Minimum number of units required for the degree:\s*(\d+)", page_text, re.I)
    if not m:
        m = re.search(r"Total number of units for the degree\s*(\d+)", page_text, re.I)
    if m:
        total_units = int(m.group(1))

    # SCS gen-ed notes
    if meta["school"].startswith("SCS"):
        if re.search(r"36 units", page_text) and re.search(r"Science and Engineering", page_text):
            b.note(
                "Science/Engineering: minimum 36 units from MCS and/or CIT "
                "(see SCS General Education); not expanded to a finite course list"
            )
        if re.search(r"63 units", page_text) and re.search(r"Humanities and Arts", page_text):
            b.note(
                "Humanities/Arts: minimum 63 units from Dietrich and/or CFA "
                "(see SCS General Education); finite lists only where the major page spells them out"
            )
        b.uncertain.append(
            "min_grade='C' / min_grade_applies_to=required is a heuristic from common SCS prereq rules"
        )

    # Dedup groups
    dedup = []
    seen = set()
    for g in b.groups:
        key = (
            g["name"],
            g.get("choose"),
            tuple(g.get("options") or []),
            json.dumps(g.get("bundle_options") or [], sort_keys=True),
            g.get("open_ended", False),
        )
        if key in seen:
            continue
        seen.add(key)
        dedup.append(g)
    b.groups = dedup

    n_struct = len(b.required) + sum(len(g.get("options") or []) for g in b.groups)
    open_ended = sum(1 for g in b.groups if g.get("open_ended"))
    capture_denom = max(n_struct + len(b.notes) + open_ended * 3, 1)
    capture_pct = round(100.0 * n_struct / capture_denom, 1)

    return {
        "degree": meta["degree"],
        "school": meta["school"],
        "source_url": meta["url"],
        "total_credits": total_units,
        "total_units": total_units,
        "min_grade": "C",
        "min_grade_applies_to": list(b.required),
        "required_courses": b.required,
        "required_courses_detail": b.required_detail,
        "groups": b.groups,
        "notes": b.notes,
        "course_units": b.course_units,
        "course_titles": b.course_titles,
        "uncertain": b.uncertain,
        "stats": {
            "n_required": len(b.required),
            "n_groups": len(b.groups),
            "n_group_options": sum(len(g.get("options") or []) for g in b.groups),
            "n_notes": len(b.notes),
            "n_open_ended_groups": open_ended,
            "structural_capture_pct_approx": capture_pct,
        },
    }



def apply_section_heuristics(name: str, b: MajorBuilder, soup: BeautifulSoup):
    """
    Fix StatML / IS pages where choice sequences are under h4 headings without
    clear 'one of' headers inside every table.
    """
    if name == "Statistics and Machine Learning":
        # Drop auto-parsed Sequence / elective groups; rebuild once from headings.
        b.groups = [
            g
            for g in b.groups
            if not re.search(r"sequence|elective|machine learning/computer", g.get("name", ""), re.I)
            and not re.search(r"sequence|elective", g.get("section", ""), re.I)
        ]

        # Core required that the flat parser often loses into elective tables.
        # Confirm presence via page HTML, not just builder maps (courses may have
        # been moved out of required earlier).
        page_html = str(soup)
        for code, title in [
            ("21-127", "Concepts of Mathematics"),
            ("36-200", "Reasoning with Data"),
            ("36-401", "Modern Regression"),
            ("15-122", "Principles of Imperative Computation"),
            ("10-301", "Introduction to Machine Learning"),
            ("15-351", "Algorithms and Advanced Data Structures"),
        ]:
            if code in b.required:
                continue
            if code.replace("-", "") in page_html.replace("-", "") or code in page_html:
                b.add_required(code, title, b.course_units.get(code), "StatML core heuristic")
                b.uncertain.append(f"StatML: {code} added as core via heuristic; verify against catalog")

        # Drop spurious giant substitute groups created from OR-rows in ML table
        b.groups = [
            g for g in b.groups
            if not (
                g.get("name", "").startswith("Choose one (substitutes for 15-112)")
                and len(g.get("options") or []) > 3
            )
        ]

        # Rebuild sequence / ML elective groups once
        seen_sections = set()
        for table in soup.select("table.sc_courselist") or soup.find_all("table"):
            section = section_heading(table)
            if not re.search(r"sequence|elective", section, re.I):
                # ML elective list often under "6. Machine Learning..."
                header = table_header_tds(table)
                blob = f"{section} {header}"
                if not re.search(r"machine learning|computer science 57", blob, re.I):
                    continue
            if SKIP_SECTION_RE.search(section or ""):
                continue
            key = section
            if key in seen_sections:
                continue
            codes = [
                norm_code(a.get_text(strip=True))
                for a in table.select("a.bubblelink.code")
            ]
            codes = list(dict.fromkeys(codes))
            # Skip tiny core tables misdetected
            if len(codes) < 3:
                continue
            # Remove core required from elective options
            opt = [c for c in codes if c not in b.required]
            if not opt:
                continue
            seen_sections.add(key)
            choose = 1
            uncertain = True
            note = "StatML elective/sequence table; choose-count is approximate — verify catalog prose"
            if re.search(r"advanced data analysis|sequence 1", section, re.I) and len(opt) > 10:
                choose = 2
            b.groups.append(
                {
                    "name": section or "StatML electives",
                    "choose": choose,
                    "options": opt,
                    "section": section,
                    "uncertain": uncertain,
                    "note": note,
                }
            )
            b.uncertain.append(f"StatML group '{section}': choose={choose} heuristic")

        # Beginning Data Analysis: 36-200 required; 36-220 is alternate path — ensure group not over-required
        b.groups = [g for g in b.groups if g.get("name") != "Beginning Data Analysis"]
        if "36-220" in b.required:
            b.required = [c for c in b.required if c != "36-220"]
            b.required_detail = [d for d in b.required_detail if d["code"] != "36-220"]
        b.note(
            "StatML Beginning Data Analysis: treat 36-200 as standard required; 36-220 is an alternate listed in catalog"
        )

        if "21-090" in b.required:
            b.required = [c for c in b.required if c != "21-090"]
            b.required_detail = [d for d in b.required_detail if d["code"] != "21-090"]
            b.note("21-090 Precalculus is conditional (only if needed)")

        # Dedup required after edits
        b.required = list(dict.fromkeys(b.required))

    if name == "Information Systems":
        section_maps = []
        for table in soup.select("table.sc_courselist") or soup.find_all("table"):
            section = section_heading(table)
            if SKIP_SECTION_RE.search(section or ""):
                continue
            codes = [
                norm_code(a.get_text(strip=True))
                for a in table.select("a.bubblelink.code")
            ]
            codes = list(dict.fromkeys(codes))
            if not codes:
                continue
            section_maps.append((section, codes, table))

        new_required = []
        new_groups = []
        for section, codes, table in section_maps:
            sl = section.lower()
            if "mathematics" in sl:
                new_groups.append(
                    {
                        "name": "Mathematics prerequisite (choose one)",
                        "choose": 1,
                        "options": codes,
                        "section": section,
                    }
                )
            elif "computer science" in sl and "information systems" not in sl:
                new_groups.append(
                    {
                        "name": "Computer Science prerequisites (see placement notes)",
                        "choose": 3,
                        "options": codes,
                        "section": section,
                        "uncertain": True,
                        "note": "IS CS prereqs depend on placement; 15-112 may be replaced by 02-120; 15-121 may be replaced by 15-122",
                    }
                )
                b.uncertain.append("IS Computer Science prerequisites are placement-dependent")
            elif "information systems core" in sl:
                if codes and all(c.startswith("05-") for c in codes):
                    new_groups.append(
                        {
                            "name": "Human-centered design (choose one)",
                            "choose": 1,
                            "options": codes,
                            "section": section,
                        }
                    )
                else:
                    for c in codes:
                        if c not in new_required:
                            new_required.append(c)
            elif any(
                k in sl
                for k in [
                    "professional communications",
                    "quantitative analysis",
                    "innovation and entrepreneurship",
                ]
            ):
                new_groups.append(
                    {
                        "name": section,
                        "choose": 1,
                        "options": codes,
                        "section": section,
                    }
                )
            elif "concentration" in sl:
                new_groups.append(
                    {
                        "name": section,
                        "choose": 1,
                        "options": codes,
                        "section": section,
                        "uncertain": True,
                        "open_ended": len(codes) == 0,
                    }
                )
            else:
                b.note(f"[IS unclassified section] {section}: {codes}")

        if new_required or new_groups:
            b.required = new_required
            b.required_detail = [
                {
                    "code": c,
                    "title": b.course_titles.get(c),
                    "units": b.course_units.get(c),
                    "section": "IS core",
                }
                for c in new_required
            ]
            b.groups = new_groups
            b.note(
                "IS: rebuilt required/groups from section headings (math/breadth = choose-1; "
                "core = required; HCI block = choose-1). Concentrations may be incomplete."
            )



# ---------- prerequisite parsing ----------

TOKEN_RE = re.compile(
    r"(\(|\)|\bAND\b|\bOR\b|,|"
    r"\d{2}-\d{3}|"
    r"Min\.\s*grade\s*[A-Z][+-]?)",
    re.I,
)


def tokenize_prereq(s: str) -> list[str]:
    s = " ".join(s.split())
    s = re.split(r"\bCourse Website\b|\bAnti-req|\bCorequisite", s, maxsplit=1)[0]
    tokens = []
    pos = 0
    for m in TOKEN_RE.finditer(s):
        if m.start() > pos:
            gap = s[pos : m.start()].strip()
            if gap:
                tokens.append(gap)
        tokens.append(m.group(0).strip())
        pos = m.end()
    if pos < len(s):
        gap = s[pos:].strip()
        if gap:
            tokens.append(gap)
    out = []
    for t in tokens:
        if not t:
            continue
        if t == ",":
            if out and out[-1].upper() not in {"AND", "OR", "("}:
                out.append("AND")
            continue
        out.append(t)
    return out


def parse_prereq_tokens(tokens: list[str]) -> Any:
    def peek():
        return tokens[0] if tokens else None

    def eat(expected=None):
        if not tokens:
            return None
        if expected and tokens[0].upper() != expected.upper():
            return None
        return tokens.pop(0)

    def parse_factor():
        tok = peek()
        if tok is None:
            return None
        if tok == "(":
            eat("(")
            node = parse_expr()
            if peek() == ")":
                eat(")")
            return node
        if COURSE_CODE_RE.fullmatch(tok or ""):
            eat()
            if peek() and re.match(r"Min\.\s*grade", peek() or "", re.I):
                eat()
            return tok
        # skip unknown words but keep going
        eat()
        return parse_factor() if peek() else None

    def parse_term():
        factors = []
        f = parse_factor()
        if f is not None:
            factors.append(f)
        while peek() and peek().upper() == "AND":
            eat("AND")
            f = parse_factor()
            if f is not None:
                factors.append(f)
        if not factors:
            return None
        return factors[0] if len(factors) == 1 else {"and": factors}

    def parse_expr():
        terms = []
        t = parse_term()
        if t is not None:
            terms.append(t)
        while peek() and peek().upper() == "OR":
            eat("OR")
            t = parse_term()
            if t is not None:
                terms.append(t)
        if not terms:
            return None
        return terms[0] if len(terms) == 1 else {"or": terms}

    try:
        return parse_expr()
    except Exception:
        return None


def parse_prereq_text(text: str) -> tuple[str, Any]:
    text = " ".join(text.split())
    text = re.sub(r"^Prerequisites?:\s*", "", text, flags=re.I)
    tree = parse_prereq_tokens(tokenize_prereq(text))
    return text, tree


def load_course_catalog() -> dict[str, dict]:
    courses: dict[str, dict] = {}
    units_re = re.compile(
        r"(Fall(?:\s+and\s+Spring)?|Spring(?:\s+and\s+Fall)?|All Semesters|Intermittent|Summer)"
        r"[^:]*:\s*(\d+)\s*units?",
        re.I,
    )
    prereq_re = re.compile(
        r"Prerequisites?:\s*(.+?)(?:\s*Course Website:|\s*Anti-requisite|\s*Corequisite|$)",
        re.I,
    )
    for fname in COURSE_LISTING_FILES:
        path = RAW / fname
        if not path.exists():
            continue
        soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "lxml")
        for block in soup.select("dl.courseblock"):
            dt = block.find("dt")
            if not dt:
                continue
            title_line = " ".join(dt.get_text(" ", strip=True).split())
            m = COURSE_CODE_RE.match(title_line)
            if not m:
                continue
            code = m.group(0)
            title = title_line[m.end() :].strip()
            body = " ".join(block.get_text(" ", strip=True).split())
            units = None
            um = units_re.search(body)
            if um:
                units = int(um.group(2))
            prereq_text = prereq_tree = None
            pm = prereq_re.search(body)
            if pm:
                prereq_text, prereq_tree = parse_prereq_text(pm.group(1))
            courses[code] = {
                "code": code,
                "title": title,
                "units": units,
                "prereq_text": prereq_text,
                "prereq_tree": prereq_tree,
                "source_file": fname,
            }
    return courses


def offerings_index(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(text, "lxml")
    codes = set()
    for tr in soup.select("table#offerings tbody tr"):
        tds = tr.find_all("td")
        if not tds:
            continue
        raw = tds[0].get_text(strip=True)
        if re.fullmatch(r"\d{5}", raw):
            codes.add(raw)
    return codes


def coverage(majors: dict, offerings: set[str]) -> dict:
    report = {}
    for name, maj in majors.items():
        codes = set(maj["required_courses"])
        for g in maj["groups"]:
            codes.update(c for c in (g.get("options") or []) if isinstance(c, str))
        matched, missing = [], []
        for c in sorted(codes):
            (matched if plain_code(c) in offerings else missing).append(c)
        report[name] = {
            "n_codes": len(codes),
            "n_matched": len(matched),
            "n_missing": len(missing),
            "match_pct": round(100.0 * len(matched) / len(codes), 1) if codes else 0.0,
            "missing_sample": missing[:20],
        }
    return report


def main():
    majors_out = {}
    all_titles: dict[str, str] = {}
    all_units: dict[str, int] = {}

    for name, meta in MAJOR_PAGES.items():
        print(f"Parsing major: {name}")
        maj = parse_major_page(name, meta)
        majors_out[name] = maj
        all_titles.update(maj.get("course_titles") or {})
        all_units.update(
            {k: v for k, v in (maj.get("course_units") or {}).items() if v is not None}
        )

    print("Loading course listings for prereqs...")
    catalog = load_course_catalog()

    referenced = set()
    for maj in majors_out.values():
        referenced.update(maj["required_courses"])
        for g in maj["groups"]:
            referenced.update(c for c in (g.get("options") or []) if isinstance(c, str))

    courses_out = {}
    for code in sorted(referenced | set(catalog.keys())):
        base = catalog.get(code, {"code": code})
        entry = {
            "code": code,
            "title": base.get("title") or all_titles.get(code),
            "units": base.get("units")
            if base.get("units") is not None
            else all_units.get(code),
            "prereq_text": base.get("prereq_text"),
            "prereq_tree": base.get("prereq_tree"),
        }
        if code in referenced and code not in catalog:
            entry["uncertain"] = True
            entry["note"] = (
                "Referenced by a major page but not found in downloaded department listings"
            )
        courses_out[code] = entry

    offerings_path = Path(__file__).resolve().parents[1] / "data" / "offerings_cmu.html"
    off = offerings_index(offerings_path) if offerings_path.exists() else set()
    cov = coverage(majors_out, off)
    for name, maj in majors_out.items():
        maj["stats"]["offerings"] = cov[name]

    (ROOT / "cmu_majors.json").write_text(
        json.dumps(majors_out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (ROOT / "cmu_courses.json").write_text(
        json.dumps(courses_out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    lines = [
        "# CMU majors scrape",
        "",
        "Structured extract from the public [CMU Undergraduate Catalog](http://coursecatalog.web.cmu.edu/).",
        "Field names align with `data/majors.json`, plus CMU extras (`total_units`, `notes`, `source_url`, prereq trees).",
        "",
        "## Files",
        "",
        "- `scrape.py` — parser (reuses `raw/*.html` when present; polite GETs otherwise)",
        "- `cmu_majors.json` — per-major requirements",
        "- `cmu_courses.json` — course title / units / prereq_text / prereq_tree",
        "- `raw/` — downloaded catalog HTML",
        "",
        "## Coverage (this run)",
        "",
    ]
    for name, maj in majors_out.items():
        st = maj["stats"]
        offstat = st.get("offerings", {})
        lines += [
            f"### {name}",
            f"- source: {maj['source_url']}",
            f"- total_units: {maj['total_units']}",
            f"- required_courses: {st['n_required']}",
            f"- choice groups: {st['n_groups']} (finite options listed: {st['n_group_options']}; open-ended: {st['n_open_ended_groups']})",
            f"- notes (free-text rules): {st['n_notes']}",
            f"- approx structural capture: {st['structural_capture_pct_approx']}%",
            f"- offerings_cmu.html match: {offstat.get('n_matched')}/{offstat.get('n_codes')} ({offstat.get('match_pct')}%); missing sample: {offstat.get('missing_sample')}",
            "",
        ]
    lines += [
        "## Limitations",
        "",
        "- Free-text rules (SCS science/humanities units, open SCS electives with exclusion lists, IS concentrations, StatML sequence choose-counts) stay in `notes` or `open_ended` / `uncertain` groups.",
        "- Sample roadmaps/schedules are skipped.",
        "- `min_grade` is a heuristic (C).",
        "- Prerequisite trees are best-effort parses of catalog English.",
        "- Live catalog = current catalog year; degree rules vary by entry year.",
        "- `offerings_cmu.html` uses 5-digit codes (`15122`); matching normalizes hyphens.",
        "- No invented courses: missing listing data is marked `uncertain`.",
        "",
        "## Schema notes for the planner",
        "",
        "- CMU uses **units**. `total_credits` mirrors `total_units` for drop-in compatibility with the mock schema.",
        "- `groups[].bundle_options` holds AND-pairs (e.g. `{and:[21-325,36-226]}`) when the catalog lists a two-course option.",
        "- OR-substitutes from `or` rows or titles become choose-1 groups.",
        "",
    ]
    (ROOT / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n=== SUMMARY ===")
    for name, maj in majors_out.items():
        st = maj["stats"]
        print(
            f"{name}: required={st['n_required']} groups={st['n_groups']} "
            f"units={maj['total_units']} capture≈{st['structural_capture_pct_approx']}% "
            f"offerings={st['offerings']['n_matched']}/{st['offerings']['n_codes']}"
        )
        print("  required:", maj["required_courses"])
        for g in maj["groups"]:
            print(
                f"  group choose={g['choose']} opts={len(g.get('options') or [])} "
                f"open={g.get('open_ended')} name={g['name'][:70]}"
            )
    print(f"courses: {len(courses_out)}")


if __name__ == "__main__":
    main()
