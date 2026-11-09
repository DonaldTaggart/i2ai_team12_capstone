"""Data governance checks for the mock degree-planner dataset.

Validates catalog, majors, offerings, and Banner transcript CSVs. Emits a
structured report; optionally writes data_quality_report.md.
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import config
import data_access as da
import rules
from rules import iter_prereq_leaves, prereqs_as_tree

BANNER_HEADER = da._TRANSCRIPT_FIELDS
VALID_GRADES = set(rules._GRADE_ORDER) | {"IP", "W", "T", "P"}
TERM_CODE_RE = re.compile(r"^(000000|\d{4}(10|50|80))$")
WEEKDAYS = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def normalize_code(code: str) -> str:
    """Canonical join key: upper-case, strip spaces/hyphens (CMU 15-122 ↔ 15122)."""
    return re.sub(r"[\s\-]+", "", (code or "").strip().upper())


@dataclass
class Issue:
    severity: str  # error | warning | info
    area: str
    message: str


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)

    def add(self, severity: str, area: str, message: str) -> None:
        self.issues.append(Issue(severity, area, message))

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def to_markdown(self) -> str:
        lines = ["# Data quality report", ""]
        lines.append(f"Total issues: {len(self.issues)} "
                     f"({len(self.errors)} errors, {len(self.warnings)} warnings, "
                     f"{sum(1 for i in self.issues if i.severity == 'info')} info)")
        lines.append("")
        by_area: dict[str, list[Issue]] = defaultdict(list)
        for issue in self.issues:
            by_area[issue.area].append(issue)
        for area in sorted(by_area):
            lines.append(f"## {area}")
            lines.append("")
            for issue in by_area[area]:
                lines.append(f"- **{issue.severity}**: {issue.message}")
            lines.append("")
        return "\n".join(lines)


def _check_prereq_acyclic(catalog: dict, report: Report) -> None:
    graph = {code: list(iter_prereq_leaves(prereqs_as_tree(info.get("prereqs"))))
             for code, info in catalog.items()}
    visiting, visited = set(), set()

    def dfs(node: str, path: list[str]) -> None:
        if node in visiting:
            cycle_from = path[path.index(node):] + [node]
            report.add("error", "prereqs", f"Cycle in prerequisite graph: {' → '.join(cycle_from)}")
            return
        if node in visited or node not in graph:
            return
        visiting.add(node)
        for nxt in graph[node]:
            dfs(nxt, path + [node])
        visiting.remove(node)
        visited.add(node)

    for code in graph:
        dfs(code, [])


def check_catalog(catalog: dict, report: Report) -> None:
    if not catalog:
        report.add("error", "catalog", "Catalog is empty")
        return
    for code, info in catalog.items():
        if info.get("code") and info["code"] != code:
            report.add("warning", "catalog", f"{code}: inner code field is {info['code']!r}")
        credits = info.get("credits")
        if not isinstance(credits, (int, float)) or credits <= 0:
            report.add("error", "catalog", f"{code}: credits must be positive, got {credits!r}")
        for p in iter_prereq_leaves(prereqs_as_tree(info.get("prereqs"))):
            if p not in catalog:
                report.add("error", "catalog", f"{code}: prereq {p} not in catalog")
    _check_prereq_acyclic(catalog, report)
    report.add("info", "catalog", f"{len(catalog)} courses loaded")


def check_majors(majors: dict, catalog: dict, report: Report) -> None:
    for name, major in majors.items():
        total = major.get("total_credits")
        if not isinstance(total, int) or total <= 0:
            report.add("error", "majors", f"{name}: invalid total_credits {total!r}")
        req_credits = 0
        seen = set()
        for code in major.get("required_courses", []):
            if code not in catalog:
                report.add("error", "majors", f"{name}: required course {code} missing from catalog")
                continue
            if code in seen:
                report.add("warning", "majors", f"{name}: required course {code} listed twice")
            seen.add(code)
            req_credits += catalog[code]["credits"]
        group_min = 0
        for g in major.get("groups", []):
            choose = g.get("choose", 0)
            options = g.get("options", [])
            if choose > len(options):
                report.add("error", "majors", f"{name}: group {g.get('name')!r} choose={choose} > |options|={len(options)}")
            for code in options:
                if code not in catalog:
                    report.add("error", "majors", f"{name}: group option {code} missing from catalog")
            # optimistic: cheapest `choose` options
            if options and all(c in catalog for c in options):
                cheapest = sorted(catalog[c]["credits"] for c in options)[:choose]
                group_min += sum(cheapest)
        for code in major.get("min_grade_applies_to", []):
            if code not in catalog:
                report.add("warning", "majors", f"{name}: min_grade_applies_to {code} not in catalog")
        achievable_floor = req_credits + group_min
        if isinstance(total, int) and achievable_floor > total:
            report.add("error", "majors",
                       f"{name}: required+group floor {achievable_floor} exceeds total_credits {total}")
        elif isinstance(total, int):
            report.add("info", "majors",
                       f"{name}: structured credits floor {achievable_floor}; "
                       f"need ~{total - achievable_floor} free-elective credits to reach {total}")


def check_offerings(offerings: dict, catalog: dict, majors: dict, report: Report) -> None:
    for code in catalog:
        if code not in offerings:
            report.add("error", "offerings", f"{code}: in catalog but missing from offerings")
    for code, info in offerings.items():
        if code not in catalog:
            report.add("warning", "offerings", f"{code}: in offerings but not in catalog")
        terms = info.get("terms") or []
        if not terms:
            report.add("error", "offerings", f"{code}: offered in no seasons")
        schedule = info.get("schedule") or {}
        for season in terms:
            meeting = schedule.get(season)
            if not isinstance(meeting, dict):
                report.add("error", "offerings", f"{code}: missing schedule for {season}")
                continue
            days = meeting.get("days")
            start, end = meeting.get("start"), meeting.get("end")
            if not isinstance(days, list) or not days or not all(d in WEEKDAYS for d in days):
                report.add("error", "offerings", f"{code}/{season}: invalid days {days!r}")
            if not (isinstance(start, str) and TIME_RE.fullmatch(start)):
                report.add("error", "offerings", f"{code}/{season}: invalid start {start!r}")
            if not (isinstance(end, str) and TIME_RE.fullmatch(end)):
                report.add("error", "offerings", f"{code}/{season}: invalid end {end!r}")
            elif isinstance(start, str) and TIME_RE.fullmatch(start or ""):
                sm = int(start[:2]) * 60 + int(start[3:])
                em = int(end[:2]) * 60 + int(end[3:])
                if em <= sm:
                    report.add("error", "offerings", f"{code}/{season}: end <= start")

    # Every required / option course in majors must have offering info
    needed = set()
    for major in majors.values():
        needed.update(major.get("required_courses", []))
        for g in major.get("groups", []):
            needed.update(g.get("options", []))
    for code in sorted(needed):
        if code not in offerings:
            report.add("error", "offerings", f"major-referenced {code} has no offering row")

    # Density of time conflicts (info): recycled meeting slots in seed_data
    for season in ("Fall", "Spring", "Summer"):
        slots = []
        for code, info in offerings.items():
            if season not in (info.get("terms") or []):
                continue
            meeting = rules._meeting_interval((info.get("schedule") or {}).get(season, {}))
            if meeting:
                slots.append((code, meeting))
        n_conflict_pairs = 0
        for i, (a, ma) in enumerate(slots):
            for b, mb in slots[i + 1:]:
                da_, sa, ea = ma
                db, sb, eb = mb
                if da_ & db and sa < eb and sb < ea:
                    n_conflict_pairs += 1
        report.add("info", "offerings",
                   f"{season}: {len(slots)} dated sections, {n_conflict_pairs} pairwise time conflicts "
                   f"(seed_data recycles 12 meeting slots)")


def check_transcript_file(path: Path, catalog: dict, offerings: dict, report: Report,
                          area: str = "transcripts") -> list[dict] | None:
    if not path.exists():
        report.add("error", area, f"missing file {path.name}")
        return None
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != list(BANNER_HEADER):
            report.add("error", area, f"{path.name}: header mismatch (expected Banner export order)")
            return None
        rows_raw = list(reader)

    seen_keys = set()
    for i, row in enumerate(rows_raw, start=2):
        term_code = (row.get("SHACRSE_TERM_CODE") or "").strip()
        subj = (row.get("SHACRSE_SUBJ_CODE") or "").strip().upper()
        numb = (row.get("SHACRSE_CRSE_NUMB") or "").strip().upper()
        grade = (row.get("SHACRSE_GRDE_CODE") or "").strip().upper()
        title = (row.get("SHACRSE_TITLE") or "").strip()
        if not TERM_CODE_RE.match(term_code):
            report.add("error", area, f"{path.name}:{i}: bad term code {term_code!r}")
        if grade not in VALID_GRADES:
            report.add("error", area, f"{path.name}:{i}: unexpected grade {grade!r}")
        code = subj + numb
        if code and code not in catalog and not code.startswith("ENGL"):  # export stub may use ENGL1101
            report.add("warning", area, f"{path.name}:{i}: course {code} not in mock catalog")
        key = (term_code, code, grade, title)
        if key in seen_keys:
            report.add("warning", area, f"{path.name}:{i}: duplicate row for {code} in {term_code}")
        seen_keys.add(key)
        try:
            credits = float((row.get("SHACRSE_CREDIT_HOURS") or "").strip())
            if credits < 0:
                report.add("error", area, f"{path.name}:{i}: negative credits")
        except ValueError:
            report.add("error", area, f"{path.name}:{i}: invalid credit hours")

    # Load via app parser when possible (skip unknown-catalog stub)
    try:
        transcript = da._read_transcript_csv(path)
    except Exception as exc:  # noqa: BLE001
        report.add("error", area, f"{path.name}: data_access loader failed: {exc}")
        return None

    # Prereq realism: when a course is passed/IP, its flat prereqs should appear earlier
    # (warning only — AP/transfer and retakes complicate the hard rule).
    by_code_terms: dict[str, list[tuple]] = defaultdict(list)
    for row in transcript:
        try:
            by_code_terms[row["course_code"]].append(rules.term_key(row["term"]))
        except ValueError:
            by_code_terms[row["course_code"]].append((-1, -1))
    for row in transcript:
        code = row["course_code"]
        if code not in catalog:
            continue
        if row["grade"].upper() in {"W"}:
            continue
        try:
            tkey = rules.term_key(row["term"])
        except ValueError:
            continue
        for pre in catalog[code].get("prereqs") or []:
            prior = by_code_terms.get(pre, [])
            if not prior or not any(k < tkey for k in prior):
                # allow AP (-1) as prior for anything
                if not any(k[0] < 0 for k in prior):
                    report.add("warning", area,
                               f"{path.name}: {code} in {row['term']} without earlier {pre} on transcript")
    report.add("info", area, f"{path.name}: {len(transcript)} rows OK via data_access loader")
    return transcript


def check_all(data_dir: Path | None = None,
              extra_transcripts: list[Path] | None = None) -> Report:
    data_dir = data_dir or config.DATA_DIR
    report = Report()
    catalog = json.loads((data_dir / "catalog.json").read_text(encoding="utf-8"))
    majors = json.loads((data_dir / "majors.json").read_text(encoding="utf-8"))
    # offerings via parser (uses config.OFFERINGS_PATH — ensure it points at data_dir)
    prev = config.OFFERINGS_PATH
    try:
        config.OFFERINGS_PATH = data_dir / "offerings.html"
        offerings = da.load_offerings()
    finally:
        config.OFFERINGS_PATH = prev

    check_catalog(catalog, report)
    check_majors(majors, catalog, report)
    check_offerings(offerings, catalog, majors, report)

    demo = list(data_dir.glob("banner_*.csv"))
    # exclude the unassigned export example from "demo student" realism checks partially
    for path in sorted(demo):
        if path.name.startswith("banner_syn_cmu_"):
            report.add("info", "transcripts",
                       f"{path.name}: CMU demo transcript; not checked against the mock catalog")
            continue
        check_transcript_file(path, catalog, offerings, report, area="transcripts")

    if extra_transcripts:
        for path in extra_transcripts:
            check_transcript_file(path, catalog, offerings, report, area="synthetic")

    export = data_dir / "banner_shacrse_student_export.csv"
    if not export.exists():
        report.add("error", "transcripts",
                   "banner_shacrse_student_export.csv missing (unittest DataTests expects it)")
    else:
        report.add("info", "transcripts", "banner_shacrse_student_export.csv present")

    return report


def main() -> None:
    report = check_all()
    synth_dir = config.DATA_DIR / "synthetic"
    if synth_dir.exists():
        extra = sorted(synth_dir.glob("banner_*.csv"))
        report = check_all(extra_transcripts=extra)
    out = config.BASE_DIR / "data_quality_report.md"
    # prepend fixes section if a sidecar exists
    fixes = config.BASE_DIR / "DATA_FIXES.md"
    body = report.to_markdown()
    if fixes.exists():
        body = fixes.read_text(encoding="utf-8") + "\n\n" + body
    out.write_text(body, encoding="utf-8")
    print(body)
    print(f"\nWrote {out}")
    raise SystemExit(1 if report.errors else 0)


if __name__ == "__main__":
    main()
