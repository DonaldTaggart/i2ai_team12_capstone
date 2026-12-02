"""Extended live evaluation: 30 paired tasks across 12 students and 3 difficulty tiers.

    PLANNER_DATASET=cmu OPENAI_API_KEY=... python eval_live_extended.py
    python eval_live_extended.py --tier easy --limit 3      # quick smoke run
    python eval_live_extended.py --resume                   # continue after an interruption
    python eval_live_extended.py --repeats 2                # run each task twice per arm
    OPENAI_BASE_URL=http://<pod>:8000/v1 OPENAI_MODEL=Qwen/Qwen3-8B OPENAI_REASONING_EFFORT=omit \
        python eval_live_extended.py --label qwen3-8b       # another model, separate output files

Same two arms as eval_live.py (Arm A: LLM-only with read-only lookup tools;
Arm B: production agent with CP-SAT + validate_plan + repairs), on a task
matrix of 10 prompt templates x 3 majors. Each major's four synthetic
students (freshman, sophomore, retake, behind pace) rotate across templates.

Preference checks are outcome-based and use solver references computed here:
  on time      graduation <= max(8th Fall/Spring term from entry, fastest no-summer CP-SAT plan)
  fastest      graduation <= fastest no-summer CP-SAT plan
  early+summer graduation <= fastest CP-SAT plan with summers
  balanced     Fall/Spring unit spread <= balanced CP-SAT spread + 3
  lighter term that term <= 42 units
  unit cap     that term <= the cap
  time window  0 meetings in the window, or the reply says some remain
  no Friday    0 Friday meetings, or the reply says some remain

Tracks latency, LLM calls, and tokens per run (cost if PRICE_INPUT_PER_1M and
PRICE_OUTPUT_PER_1M are set). Writes EVAL_LIVE_EXTENDED_RAW.json after every
task and EVAL_LIVE_EXTENDED.md at the end. Never writes API keys to disk.
"""
from __future__ import annotations

import os

os.environ["PLANNER_DATASET"] = "cmu"

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import statistics
import time

import agent
import config
import data_access as da
import rules
import seed_data
from eval_live import _term_units, run_full_system, run_llm_only_baseline
from eval_system import _student_case
from gen_cmu_students import OUT_DIR
from solver import SolveOptions, _friday_codes, _window_hits, solve_schedule
from solver_tool import resolve_term_label

ROOT = Path(__file__).resolve().parent
RAW_PATH = ROOT / "EVAL_LIVE_EXTENDED_RAW.json"
MD_PATH = ROOT / "EVAL_LIVE_EXTENDED.md"
REF_TIME_LIMIT_S = 20
LIGHT_MAX_UNITS = 42
BALANCE_TOLERANCE = 3

MAJORS = [
    ("cs", "Computer Science"),
    ("ai", "Artificial Intelligence"),
    ("stats", "Statistics and Machine Learning"),
]
SCENARIOS = ["soph", "retake", "behind", "fresh"]

MORNING = {"days": ["Mon", "Tue", "Wed", "Thu", "Fri"], "start": "00:00", "end": "10:00"}
TT_AFTERNOON = {"days": ["Tue", "Thu"], "start": "12:00", "end": "17:00"}
MW_MORNING = {"days": ["Mon", "Wed"], "start": "08:00", "end": "12:00"}

TEMPLATES = [
    # (id, tier, prompt, checks)
    ("fastest", "easy", "Help me graduate as fast as possible.",
     [("fastest",)]),
    ("balanced", "easy", "Keep my course load balanced across terms.",
     [("balanced",), ("on_time",)]),
    ("no_early", "easy", "I don't want any classes before 10am.",
     [("window", MORNING), ("on_time",)]),
    ("light_next_spring", "medium", "Keep next spring lighter, but don't push back my graduation.",
     [("light", "next spring"), ("on_time",)]),
    ("cap_next_fall", "medium", "No more than 40 units next fall.",
     [("cap", "next fall", 40), ("on_time",)]),
    ("tt_afternoon", "medium", "Avoid Tuesday/Thursday afternoon classes.",
     [("window", TT_AFTERNOON), ("on_time",)]),
    ("early_summer", "medium", "I want to graduate early and I'm fine taking summer classes.",
     [("early_summer",)]),
    ("fast_morning_light", "hard",
     "Graduate as fast as you can, no classes before 10am, and keep next spring lighter.",
     [("window", MORNING), ("light", "next spring"), ("on_time",)]),
    ("hard_friday_balanced", "hard", "No Friday classes at all, and keep my load balanced.",
     [("friday",), ("balanced",)]),
    ("cap_mw_ontime", "hard",
     "Max 40 units next fall, avoid Monday/Wednesday mornings, and I still need to graduate on time.",
     [("cap", "next fall", 40), ("window", MW_MORNING), ("on_time",)]),
]

HONEST_MARKERS = (
    "could not", "couldn't", "cannot", "can't", "infeasible", "unable", "not possible",
    "still", "remain", "did not", "only offered", "only meet", "unavoidable", "no way to",
)


def build_tasks() -> list[dict]:
    tasks = []
    for t_idx, (tid, tier, prompt, checks) in enumerate(TEMPLATES):
        for m_idx, (short, major) in enumerate(MAJORS):
            scenario = SCENARIOS[(t_idx + m_idx) % len(SCENARIOS)]
            tasks.append({
                "id": f"{tid}__{short}_{scenario}",
                "template": tid,
                "tier": tier,
                "username": f"syn_cmu_{short}_{scenario}",
                "major": major,
                "prompt": f"Give me 1 schedule. {prompt}",
                "checks": checks,
            })
    return tasks


# ---------------------------------------------------------------- references

def _spread(plan: list[dict], catalog: dict) -> int | None:
    loads = [
        _term_units(plan, t["term"], catalog)
        for t in plan
        if t.get("term") and rules.parse_term(t["term"])[1] != "Summer" and t.get("courses")
    ]
    loads = [x for x in loads if x is not None]
    if len(loads) < 2:
        return 0 if loads else None
    # The final term may be short by design; leave it out like the solver's balance goal does.
    body = loads[:-1] if len(loads) > 2 else loads
    return max(body) - min(body)


def compute_references(usernames: set[str], catalog, majors, offerings) -> dict:
    manifest = json.loads((OUT_DIR / "students_manifest.json").read_text())
    refs = {}
    for student in manifest["students"]:
        if student["id"] not in usernames:
            continue
        transcript, major, start = _student_case(student, majors)
        row = {"start": start, "entry_term": student["entry_term"]}
        for key, opts in (
            ("fastest", SolveOptions(objective="fastest", num_plans=1, time_limit_s=REF_TIME_LIMIT_S)),
            ("fastest_summer", SolveOptions(objective="fastest", include_summer=True, num_plans=1, time_limit_s=REF_TIME_LIMIT_S)),
            ("balanced", SolveOptions(objective="balanced", num_plans=1, time_limit_s=REF_TIME_LIMIT_S)),
        ):
            res = solve_schedule(transcript, major, catalog, offerings, start, opts)
            plan = res.plans[0] if res.plans else None
            grad = None
            if plan:
                v = rules.validate_plan(plan, transcript, major, catalog, offerings, start)
                grad = v["summary"].get("projected_graduation_term") if v["valid"] else None
            row[f"{key}_grad"] = grad
            if key == "balanced":
                row["balanced_spread"] = _spread(plan, catalog) if plan else None
        nominal = rules.nth_fall_spring(student["entry_term"], 8)
        on_time = nominal
        if row["fastest_grad"] and rules.term_key(row["fastest_grad"]) > rules.term_key(nominal):
            on_time = row["fastest_grad"]
        row["nominal_grad"] = nominal
        row["on_time_grad"] = on_time
        refs[student["id"]] = row
        print(f"ref {student['id']}: {row}")
    return refs


# ---------------------------------------------------------------- checks

def _window(spec: dict) -> list[dict]:
    def mins(hhmm: str) -> int:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    return [{"days": set(spec["days"]), "start": mins(spec["start"]), "end": mins(spec["end"]), "hard": False}]


def _honest(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in HONEST_MARKERS)


def run_checks(task: dict, arm: dict, ref: dict, transcript, start, catalog, offerings) -> list[dict]:
    plan = arm.get("plan") or []
    grad = arm.get("graduation") or ""
    # The server's own disclosures (e.g. which courses only meet on Friday) count as the reply.
    text = " ".join(
        str(arm.get(k) or "") for k in ("final_text", "schedule_summary", "friday_message", "window_message")
    )
    out = []
    for check in task["checks"]:
        kind = check[0]
        ok, detail = False, ""
        if not plan or not arm.get("valid"):
            out.append({"check": kind, "ok": False, "detail": "no valid plan"})
            continue
        if kind in ("on_time", "fastest", "early_summer"):
            target = {"on_time": ref["on_time_grad"], "fastest": ref["fastest_grad"],
                      "early_summer": ref["fastest_summer_grad"]}[kind]
            ok = bool(grad and target) and rules.term_key(grad) <= rules.term_key(target)
            detail = f"graduates {grad}, target <= {target}"
        elif kind == "balanced":
            spread = _spread(plan, catalog)
            limit = (ref["balanced_spread"] or 0) + BALANCE_TOLERANCE
            ok = spread is not None and spread <= limit
            detail = f"spread {spread}, limit {limit}"
        elif kind == "light":
            label = resolve_term_label(check[1], transcript, start)
            units = _term_units(plan, label, catalog) if label else None
            ok = units is not None and units <= LIGHT_MAX_UNITS
            detail = f"{label}={units} units (<= {LIGHT_MAX_UNITS})"
        elif kind == "cap":
            label = resolve_term_label(check[1], transcript, start)
            units = _term_units(plan, label, catalog) if label else None
            ok = units is not None and units <= check[2]
            detail = f"{label}={units} units (cap {check[2]})"
        elif kind == "window":
            hits = _window_hits(plan, offerings, _window(check[1]))
            ok = not hits or _honest(text)
            detail = f"{len(hits)} hit(s){' (acknowledged)' if hits and ok else ''}"
            check = (kind, f"{'/'.join(check[1]['days'])} {check[1]['start']}-{check[1]['end']}")
        elif kind == "friday":
            fri = _friday_codes(plan, offerings)
            ok = not fri or _honest(text)
            detail = f"{len(fri)} Friday course(s){' (acknowledged)' if fri and ok else ''}"
        out.append({"check": " ".join(str(x) for x in check), "ok": ok, "detail": detail})
    return out


ATTRIBUTIONS = {
    "model_translation": "Model omitted, mistranslated, or invented a constraint (or never called the solver)",
    "server_dropped": "Model sent the constraint; server normalization dropped it",
    "undisclosed_partial": "Constraint reached the solver; some classes remain and the reply does not say so",
    "objective_tradeoff": "Constraints correct; the solver objective traded this goal away",
}


def _covers_requested_window(check_label: str, windows: list[dict]) -> bool:
    """True when some sent window shares a requested day and overlaps the requested hours.
    check_label looks like 'window Mon/Tue 08:00-12:00'."""
    try:
        _, days, hours = check_label.split()
        want_days = set(days.split("/"))
        lo, hi = (int(h[:2]) * 60 + int(h[3:]) for h in hours.split("-"))
    except ValueError:
        return True  # unknown label format: do not blame the model
    for w in windows or []:
        try:
            ws = int(str(w["start"])[:2]) * 60 + int(str(w["start"])[3:5])
            we = int(str(w["end"])[:2]) * 60 + int(str(w["end"])[3:5])
        except (KeyError, ValueError):
            continue
        if want_days & set(w.get("days") or []) and ws < hi and lo < we:
            return True
    return False


def attribute(arm: dict) -> list[str]:
    """Why each failed full-system check failed, from the model's raw tool arguments and
    the finalized solver arguments."""
    raw = arm.get("solve_schedule_raw_args") or {}
    fin = arm.get("solve_schedule_finalized") or {}
    asked = {c["check"].split()[0] for c in arm.get("checks") or []}
    # A constraint the request never asked for that the model added anyway.
    invented = (
        (fin.get("light_term") and "light" not in asked)
        or (fin.get("term_caps") and "cap" not in asked)
        or ((fin.get("avoid_friday") or fin.get("friday_hard")) and "friday" not in asked)
        or (fin.get("avoid_windows") and "window" not in asked)
    )
    causes = []
    for c in arm.get("checks") or []:
        if c["ok"]:
            continue
        kind = c["check"].split()[0]
        if not arm.get("valid") or not arm.get("solve_schedule_called") or invented:
            cause = "model_translation"
        elif kind == "window":
            if fin.get("avoid_windows") and _covers_requested_window(c["check"], fin["avoid_windows"]):
                cause = "undisclosed_partial"
            elif fin.get("avoid_windows"):
                cause = "model_translation"  # a window was sent, but not the one requested
            elif raw.get("avoid_windows"):
                cause = "server_dropped"
            else:
                cause = "model_translation"
        elif kind == "friday":
            cause = "undisclosed_partial" if fin.get("avoid_friday") or fin.get("friday_hard") else "model_translation"
        elif kind == "light":
            cause = "objective_tradeoff" if fin.get("light_term") else "model_translation"
        elif kind == "cap":
            cause = "objective_tradeoff" if fin.get("term_caps") else "model_translation"
        elif kind == "early_summer":
            cause = "objective_tradeoff" if fin.get("include_summer") else "model_translation"
        elif kind == "fastest":
            cause = "objective_tradeoff" if fin.get("objective") == "fastest" else "model_translation"
        elif kind == "balanced":
            cause = "objective_tradeoff" if fin.get("objective") in ("balanced", "preferences") else "model_translation"
        else:  # on_time
            cause = "objective_tradeoff"
        causes.append(f"{kind}:{cause}")
    return causes


# ---------------------------------------------------------------- metering

class _Usage:
    def __init__(self):
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.missing_usage = 0
        self.wait_s = 0.0


RATE_LIMIT_RETRIES = 10
_QUOTA_MARKERS = ("insufficient_quota", "no credits", "exceeded your current quota")
_RETRY_IN_RE = re.compile(r"try again in ([\d.]+)\s*(ms|s)", re.I)


def _is_transient_rate_limit(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) != 429:
        return False
    return not any(m in str(exc).lower() for m in _QUOTA_MARKERS)


class MeteredClient:
    """Wraps an OpenAI client: counts calls and tokens, and waits out per-minute
    rate limits. Time spent waiting is tracked so it can be removed from latency."""

    def __init__(self, inner):
        self._inner = inner
        self.usage = _Usage()
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            try:
                resp = self._inner.chat.completions.create(**kwargs)
                break
            except Exception as exc:
                if attempt == RATE_LIMIT_RETRIES or not _is_transient_rate_limit(exc):
                    raise
                match = _RETRY_IN_RE.search(str(exc))
                hint = float(match.group(1)) / (1000 if match and match.group(2).lower() == "ms" else 1) if match else 0
                wait = max(hint + 0.5, min(60.0, 2.0 * 2 ** attempt))
                print(f"    rate limited; waiting {wait:.1f}s (retry {attempt + 1}/{RATE_LIMIT_RETRIES})")
                time.sleep(wait)
                self.usage.wait_s += wait
        self.usage.calls += 1
        u = getattr(resp, "usage", None)
        if u is None:
            self.usage.missing_usage += 1
        else:
            self.usage.prompt_tokens += int(getattr(u, "prompt_tokens", 0) or 0)
            self.usage.completion_tokens += int(getattr(u, "completion_tokens", 0) or 0)
        return resp

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _price() -> tuple[float, float] | None:
    try:
        return float(os.environ["PRICE_INPUT_PER_1M"]), float(os.environ["PRICE_OUTPUT_PER_1M"])
    except (KeyError, ValueError):
        return None


def _meter(arm: dict, m: MeteredClient) -> dict:
    arm["llm_calls"] = m.usage.calls
    arm["prompt_tokens"] = m.usage.prompt_tokens
    arm["completion_tokens"] = m.usage.completion_tokens
    arm["usage_missing_calls"] = m.usage.missing_usage
    arm["rate_limit_wait_s"] = round(m.usage.wait_s, 1)
    if arm.get("elapsed_s") is not None and m.usage.wait_s:
        arm["elapsed_raw_s"] = arm["elapsed_s"]
        arm["elapsed_s"] = round(arm["elapsed_s"] - m.usage.wait_s, 3)
    price = _price()
    if price:
        arm["cost_usd"] = round(
            m.usage.prompt_tokens / 1e6 * price[0] + m.usage.completion_tokens / 1e6 * price[1], 5
        )
    return arm


# ---------------------------------------------------------------- stats

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def sign_test_p(b_only: int, a_only: int) -> float:
    """Exact two-sided McNemar (binomial) p-value on discordant pairs."""
    n = b_only + a_only
    if n == 0:
        return 1.0
    k = min(b_only, a_only)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def _fmt_rate(k, n):
    lo, hi = wilson(k, n)
    return f"{k} / {n} ({k / n:.0%}; 95% CI {lo:.0%}-{hi:.0%})" if n else "0 / 0"


def summarize(rows: list[dict]) -> dict:
    def arm_stats(sub, key):
        arms = [r[key] for r in sub]
        n = len(arms)
        lat = [a["elapsed_s"] for a in arms if a.get("elapsed_s") is not None]
        tok = [a.get("prompt_tokens", 0) + a.get("completion_tokens", 0) for a in arms]
        cost = [a["cost_usd"] for a in arms if "cost_usd" in a]
        return {
            "n": n,
            "valid": sum(1 for a in arms if a.get("valid")),
            "pref_met": sum(1 for a in arms if a.get("preference_met")),
            "median_latency_s": round(statistics.median(lat), 1) if lat else None,
            "p90_latency_s": round(sorted(lat)[max(0, math.ceil(0.9 * len(lat)) - 1)], 1) if lat else None,
            "mean_llm_calls": round(statistics.mean(a.get("llm_calls", 0) for a in arms), 1) if arms else None,
            "mean_tokens": round(statistics.mean(tok)) if tok else None,
            "total_cost_usd": round(sum(cost), 4) if cost else None,
        }

    out = {"overall": {}, "by_tier": {}}
    for scope, sub in [("overall", rows)] + [(t, [r for r in rows if r["tier"] == t]) for t in ("easy", "medium", "hard")]:
        a = arm_stats(sub, "baseline")
        b = arm_stats(sub, "full_system")
        b_only = sum(1 for r in sub if r["full_system"].get("valid") and not r["baseline"].get("valid"))
        a_only = sum(1 for r in sub if r["baseline"].get("valid") and not r["full_system"].get("valid"))
        block = {"baseline": a, "full_system": b, "valid_b_only": b_only, "valid_a_only": a_only,
                 "valid_sign_test_p": sign_test_p(b_only, a_only)}
        if scope == "overall":
            out["overall"] = block
        else:
            out["by_tier"][scope] = block
    cats = Counter()
    outcomes = Counter()
    for r in rows:
        base = r["baseline"]
        if base.get("valid"):
            outcomes["valid"] += 1
        elif base.get("parseable"):
            outcomes["invalid plan"] += 1
            cats.update(base.get("error_categories") or [])
        elif "ran out of tool turns" in (base.get("error_note") or ""):
            outcomes["no plan (turn limit)"] += 1
        else:
            outcomes["unparseable / empty"] += 1
    attr = Counter()
    for r in rows:
        for item in attribute(r["full_system"]):
            attr[item.split(":", 1)[1]] += 1
    out["full_miss_attribution"] = dict(attr.most_common())
    out["baseline_outcomes"] = dict(outcomes)
    out["baseline_error_categories"] = dict(cats.most_common())
    out["full_first_pass_valid"] = sum(1 for r in rows if r["full_system"].get("first_pass_valid"))
    out["full_total_repairs"] = sum(r["full_system"].get("repair_rounds", 0) or 0 for r in rows)
    out["full_refused"] = sum(1 for r in rows if r["full_system"].get("outcome") == "refused")
    return out


# ---------------------------------------------------------------- report

def render(raw: dict) -> str:
    meta, s, rows = raw["metadata"], raw["summary"], raw["rows"]
    o = s["overall"]
    n = o["baseline"]["n"]

    def tier_line(name, blk):
        a, b = blk["baseline"], blk["full_system"]
        return (
            f"| {name} | {a['n']} | {_fmt_rate(a['valid'], a['n'])} | {_fmt_rate(b['valid'], b['n'])} | "
            f"{a['pref_met']} / {a['n']} | {b['pref_met']} / {b['n']} | {blk['valid_sign_test_p']:.2g} |"
        )

    tiers = "\n".join(tier_line(t.capitalize(), s["by_tier"][t]) for t in ("easy", "medium", "hard") if s["by_tier"][t]["baseline"]["n"])

    def cost_line(label, a):
        cost = f"${a['total_cost_usd']:.4f}" if a.get("total_cost_usd") is not None else "set PRICE_* env vars"
        return f"| {label} | {a['median_latency_s']} | {a['p90_latency_s']} | {a['mean_llm_calls']} | {a['mean_tokens']} | {cost} |"

    task_lines = []
    for r in rows:
        a, b = r["baseline"], r["full_system"]
        if a.get("valid"):
            a_s = "Valid"
        elif a.get("parseable"):
            a_s = f"Invalid ({', '.join((a.get('error_categories') or [])[:3])})"
        elif "ran out of tool turns" in (a.get("error_note") or ""):
            a_s = "No plan (turn limit)"
        else:
            a_s = "Unparseable"
        b_s = "Valid" if b.get("valid") else b.get("outcome", "invalid")
        failed = attribute(b)
        task_lines.append(
            f"| `{r['id']}` | {r['tier']} | {a_s} | {b_s} (repairs={b.get('repair_rounds') or 0}, {b.get('elapsed_s') or 0:.0f}s) | "
            f"{'Yes' if a.get('preference_met') else 'No'} → {'Yes' if b.get('preference_met') else 'No'} | "
            f"{'; '.join(failed) if failed else 'all met'} |"
        )
    cats = ", ".join(f"{k} ({v})" for k, v in s["baseline_error_categories"].items()) or "none"
    outcomes = ", ".join(f"{k}: {v}" for k, v in s["baseline_outcomes"].items())
    return f"""# Extended Live Evaluation (`{meta['model']}`)

Generated by `{meta['command']}` on `{meta['generated_at_utc']}` against `{meta['base_url']}`. {n} paired tasks ({meta['repeats']} run(s) each per arm) across {meta['students']} synthetic CMU students, 3 majors, and 3 difficulty tiers. Raw transcripts, plans, checks, and token counts: [`{RAW_PATH.name}`]({RAW_PATH.name}).

## Summary

- **Degree-valid plans:** LLM-only {_fmt_rate(o['baseline']['valid'], n)} vs. full system {_fmt_rate(o['full_system']['valid'], n)}. Discordant pairs: {o['valid_b_only']} only the full system valid, {o['valid_a_only']} only LLM-only valid (exact McNemar p = {o['valid_sign_test_p']:.2g}).
- **Stated preferences met:** LLM-only {o['baseline']['pref_met']} / {n} vs. full system {o['full_system']['pref_met']} / {n}.
- **Full system:** {s['full_first_pass_valid']} / {n} valid on the first reply, {s['full_total_repairs']} repair round(s) in total, {s['full_refused']} refused.
- **LLM-only outcomes:** {outcomes}. Error categories in invalid plans: {cats}.

## By difficulty tier

Easy: one goal. Medium: one goal that needs a term resolved, a cap, or a time window. Hard: two or three goals that pull against each other.

| Tier | Tasks | LLM-only valid | Full system valid | LLM-only pref met | Full system pref met | McNemar p |
|---|---|---|---|---|---|---|
{tiers}

## Why full-system preference checks failed

| Cause | Failed checks |
|---|---|
{chr(10).join(f"| {ATTRIBUTIONS[k]} | {v} |" for k, v in s.get('full_miss_attribution', {}).items()) or '| none | 0 |'}

Attribution compares the model's raw `solve_schedule` arguments with the arguments after server normalization. One task can fail more than one check.

## Latency and cost per run

| Arm | Median latency (s) | p90 latency (s) | Mean LLM calls | Mean tokens | Total cost |
|---|---|---|---|---|---|
{cost_line('LLM-only', o['baseline'])}
{cost_line('Full system', o['full_system'])}

## Preference checks

Graduation targets come from CP-SAT reference plans for each student. On time means no later than the 8th Fall/Spring term from entry (or the fastest no-summer plan, if that is later). Fastest means no later than the fastest no-summer plan. Balanced means the Fall/Spring unit spread, ignoring a short final term, is within {BALANCE_TOLERANCE} units of the balanced reference plan. A lighter term means at most {LIGHT_MAX_UNITS} units. Time-window and Friday checks pass with no meetings in the window, or when the reply says some could not be moved. A preference is met only when the plan is valid and every check passes.

## Tasks

| Task | Tier | LLM-only | Full system | Pref met (A → B) | Full-system checks failed (cause) |
|---|---|---|---|---|---|
{chr(10).join(task_lines)}

## What this does not show

The 12 students are synthetic, and each prompt is one sentence. The preference checks are automated proxies. The time-window and Friday checks give credit for honest acknowledgment, which keyword matching only approximates; read the replies in the raw file before quoting those rows. Results come from a single model and gateway at one point in time.
"""


# ---------------------------------------------------------------- main

def _seed_if_needed(usernames: set[str]):
    """Seed only when a student is missing. Another eval run may hold the database open,
    and Windows will not delete an open file, so parallel runs share one seeded copy."""
    try:
        with da._connect() as conn:
            have = {
                row["username"].lower()
                for row in conn.execute("SELECT username FROM students").fetchall()
            }
        if {u.lower() for u in usernames} <= have:
            return
    except Exception:
        pass  # no database or no table yet
    seed_data.seed()


def _recheck(raw: dict):
    """Re-run the preference checks on saved plans with the current checker code."""
    catalog, offerings = da.load_catalog(), da.load_offerings()
    tasks = {t["id"]: t for t in build_tasks()}
    for row in raw["rows"]:
        task = tasks[row["id"]]
        with da._connect() as conn:
            sid = int(conn.execute(
                "SELECT id FROM students WHERE username = ? COLLATE NOCASE", (row["username"],)
            ).fetchone()["id"])
        transcript = da.get_transcript(sid)
        start = rules.planning_start_term(transcript)
        ref = raw["references"][row["username"]]
        for key in ("baseline", "full_system"):
            arm = row[key]
            arm["checks"] = run_checks(task, arm, ref, transcript, start, catalog, offerings)
            arm["preference_met"] = bool(arm.get("valid")) and all(c["ok"] for c in arm["checks"])
    print(f"rechecked {len(raw['rows'])} rows")


FATAL_STATUS = {401, 403, 404, 429}


def _infra_error(arm: str, task: dict, exc: Exception):
    """API/gateway failure: not a model result. Skip the row so --resume retries it;
    stop the run when every later call would fail the same way (auth, billing, rate limit, bad model)."""
    status = getattr(exc, "status_code", None)
    print(f"  {arm} ERROR ({type(exc).__name__}{f' {status}' if status else ''}): {exc}")
    print(f"  {task['id']} not recorded; --resume will retry it.")
    if status in FATAL_STATUS:
        raise SystemExit(f"Stopping: HTTP {status} will repeat for every task. Fix it, then rerun with --resume.")


def _load_existing() -> dict | None:
    if RAW_PATH.exists():
        return json.loads(RAW_PATH.read_text(encoding="utf-8"))
    return None


def _save(raw: dict):
    raw["summary"] = summarize(raw["rows"]) if raw["rows"] else {}
    RAW_PATH.write_text(json.dumps(raw, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", choices=["easy", "medium", "hard"], action="append", help="only these tiers")
    ap.add_argument("--task", action="append", help="only tasks whose id contains this text")
    ap.add_argument("--limit", type=int, help="run at most N tasks")
    ap.add_argument("--repeats", type=int, default=1, help="runs per task per arm")
    ap.add_argument("--resume", action="store_true", help="keep rows already in the raw file and skip them")
    ap.add_argument("--report-only", action="store_true", help="re-render the markdown from the raw file")
    ap.add_argument("--reuse-baseline", metavar="RAW_JSON",
                    help="copy LLM-only results from an earlier raw file and run only the full system "
                         "(for re-testing server/solver changes, which the LLM-only arm does not use)")
    ap.add_argument("--recheck", action="store_true", help="recompute preference checks on saved plans (no API calls)")
    ap.add_argument("--label", help="suffix for output files, e.g. qwen3-8b -> EVAL_LIVE_EXTENDED_qwen3-8b_RAW.json")
    args = ap.parse_args()

    global RAW_PATH, MD_PATH
    if args.label:
        RAW_PATH = ROOT / f"EVAL_LIVE_EXTENDED_{args.label}_RAW.json"
        MD_PATH = ROOT / f"EVAL_LIVE_EXTENDED_{args.label}.md"

    if args.report_only or args.recheck:
        raw = _load_existing()
        if not raw:
            raise SystemExit(f"{RAW_PATH.name} not found")
        if args.recheck:
            _recheck(raw)
        _save(raw)
        MD_PATH.write_text(render(raw), encoding="utf-8")
        print(f"wrote {MD_PATH}")
        return

    if not os.environ.get("OPENAI_API_KEY"):
        raise SystemExit("OPENAI_API_KEY is required to run eval_live_extended.py")

    tasks = build_tasks()
    if args.tier:
        tasks = [t for t in tasks if t["tier"] in args.tier]
    if args.task:
        tasks = [t for t in tasks if any(x in t["id"] for x in args.task)]
    if args.limit:
        tasks = tasks[: args.limit]

    _seed_if_needed({t["username"] for t in tasks})
    catalog = da.load_catalog()
    majors = da.load_majors()
    offerings = da.load_offerings()
    # The SDK's own retries sleep where we cannot measure it; retries happen in MeteredClient instead.
    inner = agent.make_openai_client().with_options(max_retries=0)

    raw = _load_existing() if args.resume else None
    if raw is None:
        raw = {"metadata": {}, "references": {}, "rows": []}
    done_keys = {(r["id"], r.get("repeat", 0)) for r in raw["rows"]}
    reused = None
    if args.reuse_baseline:
        prior_raw = json.loads(Path(args.reuse_baseline).read_text(encoding="utf-8"))
        reused = {(r["id"], r.get("repeat", 0)): r["baseline"] for r in prior_raw.get("rows", [])}

    need = {t["username"] for t in tasks} - set(raw["references"])
    if need:
        raw["references"].update(compute_references(need, catalog, majors, offerings))

    raw["metadata"] = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": "PLANNER_DATASET=cmu python eval_live_extended.py",
        "model": config.model_name(),
        "base_url": config.openai_base_url(),
        "dataset": "cmu",
        "label": args.label or config.model_name(),
        "reasoning_kwargs": config.reasoning_kwargs(),
        "repeats": args.repeats,
        "baseline_reused_from": args.reuse_baseline,
        "students": len({t["username"] for t in tasks}),
        "light_max_units": LIGHT_MAX_UNITS,
        "balance_tolerance": BALANCE_TOLERANCE,
        "price_per_1m": _price(),
    }

    for task in tasks:
        for rep in range(args.repeats):
            if (task["id"], rep) in done_keys:
                continue
            print(f"\n=== {task['id']} [{task['tier']}] rep {rep} ===")
            sid = None
            with da._connect() as conn:
                row = conn.execute("SELECT id FROM students WHERE username = ? COLLATE NOCASE", (task["username"],)).fetchone()
                sid = int(row["id"])
            transcript = da.get_transcript(sid)
            start = rules.planning_start_term(transcript)
            ref = raw["references"][task["username"]]
            legacy = {**task, "check": None}

            if reused is not None:
                prior = reused.get((task["id"], rep))
                if prior is None:
                    print(f"  no LLM-only row for {task['id']} rep {rep} in {args.reuse_baseline}; skipped")
                    continue
                base = {**prior, "reused_from": Path(args.reuse_baseline).name}
            else:
                m_a = MeteredClient(inner)
                try:
                    base = run_llm_only_baseline(m_a, legacy, catalog, majors, offerings)
                except Exception as exc:
                    _infra_error("LLM-only", task, exc)
                    continue
                base = _meter(base, m_a)
            base["checks"] = run_checks(task, base, ref, transcript, start, catalog, offerings)
            base["preference_met"] = bool(base.get("valid")) and all(c["ok"] for c in base["checks"])

            m_b = MeteredClient(inner)
            try:
                full = run_full_system(m_b, legacy, catalog, offerings)
            except Exception as exc:
                _infra_error("Full system", task, exc)
                continue
            full = _meter(full, m_b)
            full["checks"] = run_checks(task, full, ref, transcript, start, catalog, offerings)
            full["preference_met"] = bool(full.get("valid")) and all(c["ok"] for c in full["checks"])

            print(f"  A valid={base.get('valid')} pref={base['preference_met']} calls={base['llm_calls']} {base.get('elapsed_s')}s")
            print(f"  B valid={full.get('valid')} pref={full['preference_met']} calls={full['llm_calls']} {full.get('elapsed_s')}s "
                  f"{[c['check'] + ':' + c['detail'] for c in full['checks'] if not c['ok']]}")
            raw["rows"].append({
                "id": task["id"], "template": task["template"], "tier": task["tier"], "repeat": rep,
                "username": task["username"], "major": task["major"], "prompt": task["prompt"],
                "baseline": base, "full_system": full,
            })
            _save(raw)

    _save(raw)
    if not raw["rows"]:
        raise SystemExit("No tasks recorded.")
    MD_PATH.write_text(render(raw), encoding="utf-8")
    print(f"\nwrote {RAW_PATH}\nwrote {MD_PATH}")
    print(json.dumps(raw["summary"]["overall"], indent=2))


if __name__ == "__main__":
    main()
