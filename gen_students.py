"""Generate ~30 synthetic Banner-format transcripts (reproducible).

Transcripts respect catalog prerequisites and offering seasons. Output:
  data/synthetic/banner_<id>.csv
  data/synthetic/students_manifest.json
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

import config
import data_access as da
import rules

HEADER = da._TRANSCRIPT_FIELDS
SEASON_TO_SUFFIX = {"Spring": "10", "Summer": "50", "Fall": "80"}
LETTER_GRADES = ["A", "A-", "B+", "B", "B-", "C+", "C"]
LOW_GRADES = ["C-", "D+", "D"]  # below CS/Math min C when applicable


def _term_code(term: str) -> str:
    if term == "AP Exam":
        return "000000"
    year, season = rules.parse_term(term)
    return f"{year}{SEASON_TO_SUFFIX[season]}"


def _split_code(code: str) -> tuple[str, str]:
    # CS101 -> CS, 101; MATH210 -> MATH, 210
    i = 0
    while i < len(code) and code[i].isalpha():
        i += 1
    return code[:i], code[i:]


def _row(term: str, code: str, title: str, grade: str, credits, crn: str = "") -> dict:
    subj, numb = _split_code(code)
    return {
        "SHACRSE_TERM_CODE": _term_code(term),
        "SHACRSE_SUBJ_CODE": subj,
        "SHACRSE_CRSE_NUMB": numb,
        "SHACRSE_CRN": crn,
        "SHACRSE_TITLE": title,
        "SHACRSE_GRDE_CODE": grade,
        "SHACRSE_CREDIT_HOURS": f"{float(credits):.2f}",
        "SHACRSE_RPT_IND": "I",
    }


def _offered_in(offerings, code, season) -> bool:
    return season in (offerings.get(code) or {}).get("terms", [])


def _can_take(code, completed, catalog) -> bool:
    for pre in catalog[code].get("prereqs") or []:
        if pre not in completed:
            return False
    return True


def _simulate_history(
    rng: random.Random,
    catalog: dict,
    offerings: dict,
    major: dict,
    *,
    entry_term: str,
    n_completed_terms: int,
    courses_per_term: tuple[int, int],
    include_current_ip: bool,
    force_retake: str | None = None,
    ap_courses: list[str] | None = None,
    prefer_light: bool = False,
    heavy: bool = False,
) -> list[dict]:
    """Walk term-by-term picking offered courses whose prereqs are met."""
    rows: list[dict] = []
    completed: set[str] = set()
    # AP first
    for code in ap_courses or []:
        info = catalog[code]
        rows.append(_row("AP Exam", code, info["title"], "T", info["credits"]))
        completed.add(code)

    # Candidate preference: major required first, then group options, then gen-ed-ish
    required = list(major["required_courses"])
    group_opts = [c for g in major.get("groups", []) for c in g["options"]]
    other = [c for c in catalog if c not in required and c not in group_opts]

    def priority(code: str) -> int:
        if code in required:
            return 0
        if code in group_opts:
            return 1
        return 2

    term = entry_term
    terms_done = 0
    while terms_done < n_completed_terms:
        season = rules.parse_term(term)[1]
        if season == "Summer" and rng.random() < 0.7:
            term = rules.next_term(term, include_summer=True)
            continue
        lo, hi = courses_per_term
        if prefer_light:
            hi = min(hi, 3)
        if heavy:
            lo, hi = max(lo, 5), max(hi, 6)
        target = rng.randint(lo, hi)

        candidates = [
            c for c in catalog
            if c not in completed
            and _offered_in(offerings, c, season)
            and _can_take(c, completed, catalog)
        ]
        candidates.sort(key=lambda c: (priority(c), c))
        # shuffle within priority bands
        bands: dict[int, list[str]] = {}
        for c in candidates:
            bands.setdefault(priority(c), []).append(c)
        ordered = []
        for p in sorted(bands):
            band = bands[p]
            rng.shuffle(band)
            ordered.extend(band)

        # Avoid time conflicts within the term
        picked = []
        picked_meetings = []
        for code in ordered:
            if len(picked) >= target:
                break
            meeting = rules._meeting_interval(
                (offerings[code].get("schedule") or {}).get(season, {})
            )
            if meeting is None:
                continue
            days, start, end = meeting
            conflict = False
            for od, os_, oe in picked_meetings:
                if days & od and start < oe and os_ < end:
                    conflict = True
                    break
            if conflict:
                continue
            picked.append(code)
            picked_meetings.append((days, start, end))

        is_last = terms_done == n_completed_terms - 1
        for code in picked:
            info = catalog[code]
            if include_current_ip and is_last:
                grade = "IP"
            elif force_retake and code == force_retake and code not in completed:
                grade = rng.choice(["D+", "D", "C-"])
            else:
                grade = rng.choice(LETTER_GRADES)
            rows.append(_row(term, code, info["title"], grade, info["credits"]))
            if grade != "IP" and rules.passed(grade):
                # even below-min counts as "taken" for prereq purposes in our sim
                completed.add(code)
            elif grade == "IP":
                completed.add(code)  # assume pass for subsequent planning realism within history
            # note: for force_retake we still add to completed so later courses can build;
            # the D+/C- remains on the transcript for retake detection.

        terms_done += 1
        term = rules.next_term(term, include_summer=False)

    # If force_retake never got a below-min grade, try one realistic low-grade attempt
    # only when prerequisites are already satisfied (AP / earlier terms).
    if force_retake and not any(
        r["SHACRSE_SUBJ_CODE"] + r["SHACRSE_CRSE_NUMB"] == force_retake
        and r["SHACRSE_GRDE_CODE"] in {"D+", "D", "D-", "C-"}
        for r in rows
    ):
        info = catalog[force_retake]
        done_codes = set()
        for r in rows:
            code = r["SHACRSE_SUBJ_CODE"] + r["SHACRSE_CRSE_NUMB"]
            g = r["SHACRSE_GRDE_CODE"]
            if g in {"IP", "T", "P"} or (g in LETTER_GRADES or g in LOW_GRADES):
                done_codes.add(code)
        if _can_take(force_retake, done_codes - {force_retake}, catalog):
            # place after AP rows
            rows.insert(len(ap_courses or []),
                        _row(entry_term, force_retake, info["title"], "D+", info["credits"]))

    return rows


SCENARIOS = [
    # id, major, tags, builder kwargs-ish
    ("syn_fresh_cs_empty", "Computer Science", ["freshman", "empty"],
     dict(entry="Fall 2027", n=0, per=(0, 0), ip=False, ap=[])),
    ("syn_fresh_math_ap", "Mathematics", ["freshman", "ap_only"],
     dict(entry="Fall 2027", n=0, per=(0, 0), ip=False, ap=["MATH101", "ENG101"])),
    ("syn_fresh_cs_ap", "Computer Science", ["freshman", "ap_only"],
     dict(entry="Fall 2027", n=0, per=(0, 0), ip=False, ap=["CS101", "MATH101", "ENG101"])),
    ("syn_soph_cs_ontrack", "Computer Science", ["sophomore", "on_track"],
     dict(entry="Fall 2025", n=3, per=(4, 5), ip=True, ap=[])),
    ("syn_soph_math_ontrack", "Mathematics", ["sophomore", "on_track"],
     dict(entry="Fall 2025", n=3, per=(4, 5), ip=True, ap=["MATH101"])),
    ("syn_junior_cs_ontrack", "Computer Science", ["junior", "on_track"],
     dict(entry="Fall 2024", n=5, per=(4, 5), ip=True, ap=[])),
    ("syn_junior_math_ontrack", "Mathematics", ["junior", "on_track"],
     dict(entry="Fall 2024", n=5, per=(4, 5), ip=True, ap=[])),
    ("syn_cs_retake_cs102", "Computer Science", ["retake", "below_min"],
     dict(entry="Fall 2025", n=3, per=(4, 5), ip=True, ap=[], force="CS102")),
    ("syn_cs_retake_cs210", "Computer Science", ["retake", "below_min"],
     dict(entry="Fall 2024", n=5, per=(4, 5), ip=True, ap=[], force="CS210")),
    ("syn_math_retake_math220", "Mathematics", ["retake", "below_min", "junior"],
     dict(entry="Fall 2024", n=5, per=(4, 5), ip=True, ap=["MATH101"], force="MATH220")),
    ("syn_cs_behind", "Computer Science", ["behind_pace", "light_load"],
     dict(entry="Fall 2024", n=5, per=(2, 3), ip=True, ap=[], light=True)),
    ("syn_math_behind", "Mathematics", ["behind_pace", "light_load"],
     dict(entry="Fall 2024", n=5, per=(2, 3), ip=True, ap=[], light=True)),
    ("syn_cs_heavy", "Computer Science", ["heavy_load", "sophomore"],
     dict(entry="Fall 2025", n=3, per=(5, 6), ip=True, ap=[], heavy=True)),
    ("syn_math_heavy", "Mathematics", ["heavy_load", "sophomore"],
     dict(entry="Fall 2025", n=3, per=(5, 6), ip=True, ap=[], heavy=True)),
    ("syn_cs_transferish", "Computer Science", ["transfer", "ap_heavy"],
     dict(entry="Fall 2026", n=1, per=(4, 5), ip=True,
          ap=["CS101", "MATH101", "MATH102", "ENG101", "ENG102", "HIST101", "PSY101"])),
    ("syn_math_transferish", "Mathematics", ["transfer", "ap_heavy"],
     dict(entry="Fall 2026", n=1, per=(4, 5), ip=True,
          ap=["MATH101", "MATH102", "MATH210", "ENG101", "CS101", "PHIL101"])),
    ("syn_cs_near_grad", "Computer Science", ["senior", "near_graduation"],
     dict(entry="Fall 2023", n=7, per=(4, 5), ip=True, ap=["MATH101"])),
    ("syn_math_near_grad", "Mathematics", ["senior", "near_graduation"],
     dict(entry="Fall 2023", n=7, per=(4, 5), ip=True, ap=["MATH101", "ENG101"])),
    ("syn_cs_tight", "Computer Science", ["tight_horizon", "junior"],
     dict(entry="Fall 2024", n=4, per=(3, 4), ip=True, ap=[])),
    ("syn_math_tight", "Mathematics", ["tight_horizon", "junior"],
     dict(entry="Fall 2024", n=4, per=(3, 4), ip=True, ap=[])),
    ("syn_cs_soph_ap", "Computer Science", ["sophomore", "ap_only_start"],
     dict(entry="Fall 2025", n=3, per=(4, 5), ip=True, ap=["CS101", "MATH101"])),
    ("syn_cs_fail_then_ok", "Computer Science", ["retake", "not_passed_then_progress"],
     dict(entry="Fall 2025", n=3, per=(4, 5), ip=True, ap=[], force="CS102")),
    ("syn_math_soph_emptyish", "Mathematics", ["sophomore", "behind_pace"],
     dict(entry="Fall 2025", n=3, per=(2, 3), ip=True, ap=[], light=True)),
    ("syn_cs_junior_heavy", "Computer Science", ["junior", "heavy_load"],
     dict(entry="Fall 2024", n=5, per=(5, 6), ip=True, ap=[], heavy=True)),
    ("syn_math_junior_ontrack2", "Mathematics", ["junior", "on_track"],
     dict(entry="Fall 2024", n=5, per=(4, 5), ip=True, ap=["MATH101"])),
    ("syn_cs_senior_almost", "Computer Science", ["senior", "near_graduation"],
     dict(entry="Fall 2023", n=6, per=(4, 5), ip=True, ap=["CS101", "MATH101", "ENG101"])),
    ("syn_cs_incoming_summer", "Computer Science", ["freshman", "empty"],
     dict(entry="Fall 2027", n=0, per=(0, 0), ip=False, ap=[])),
    ("syn_math_fresh_transfer_p", "Mathematics", ["freshman", "transfer"],
     dict(entry="Fall 2027", n=0, per=(0, 0), ip=False, ap=["MATH101", "MATH102", "ENG101", "PSY101"])),
    ("syn_cs_mid_retake", "Computer Science", ["retake", "sophomore"],
     dict(entry="Fall 2025", n=3, per=(4, 5), ip=True, ap=[], force="MATH101")),
    ("syn_math_near_tight", "Mathematics", ["senior", "tight_horizon"],
     dict(entry="Fall 2023", n=6, per=(3, 4), ip=True, ap=[])),
]


def generate(seed: int = 89112, out_dir: Path | None = None) -> dict:
    out_dir = out_dir or (config.DATA_DIR / "synthetic")
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog = da.load_catalog()
    offerings = da.load_offerings()
    majors = da.load_majors()
    rng = random.Random(seed)

    manifest = []
    for sid, major_name, tags, kw in SCENARIOS:
        major = majors[major_name]
        rows = _simulate_history(
            rng, catalog, offerings, major,
            entry_term=kw["entry"],
            n_completed_terms=kw["n"],
            courses_per_term=kw["per"],
            include_current_ip=kw["ip"],
            force_retake=kw.get("force"),
            ap_courses=kw.get("ap") or [],
            prefer_light=kw.get("light", False),
            heavy=kw.get("heavy", False),
        )
        # Transfer-ish: flip some AP T grades to P
        if "transfer" in tags:
            for r in rows:
                if r["SHACRSE_TERM_CODE"] == "000000" and r["SHACRSE_GRDE_CODE"] == "T":
                    if rng.random() < 0.4:
                        r["SHACRSE_GRDE_CODE"] = "P"

        path = out_dir / f"banner_{sid}.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=HEADER)
            writer.writeheader()
            writer.writerows(rows)

        # Validate load + course_states
        transcript = da._read_transcript_csv(path)
        states = rules.course_states(
            transcript,
            set(major.get("min_grade_applies_to", [])),
            major.get("min_grade", "C"),
        )
        start = rules.planning_start_term(transcript)
        notes = []
        if any(s["state"] == "passed_below_min" for s in states.values()):
            notes.append("has_retake")
        if not transcript:
            notes.append("empty_transcript")
        earned = sum(s["credits"] for s in states.values() if s["state"] != "not_passed")
        notes.append(f"earned_or_ip≈{earned}")
        notes.append(f"planning_start={start}")

        manifest.append({
            "id": sid,
            "major": major_name,
            "scenario_tags": tags,
            "n_rows": len(rows),
            "planning_start_term": start,
            "expected_notes": notes,
            "path": str(path.relative_to(config.BASE_DIR)),
        })

    man_path = out_dir / "students_manifest.json"
    man_path.write_text(json.dumps({"seed": seed, "students": manifest}, indent=2), encoding="utf-8")
    print(f"Wrote {len(manifest)} students to {out_dir}")
    return {"seed": seed, "students": manifest}


if __name__ == "__main__":
    generate()
