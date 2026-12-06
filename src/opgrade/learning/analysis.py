"""Learning from graded cards: how far the machine's suggestions are from human decisions, and
re-fitted suggestion scales.

Examples = completed, real (not simulated) sessions, taken with an active camera calibration and
not marked as a test by the operator. The machine's measured "points" per criterion are paired
with the subgrade the operator finally chose; the final grade is paired with the reference grade
of cards already graded by PSA/BGS/CGC...

Nothing here changes the rules by itself: `propose_rules` builds a NEW rules version that an
administrator must apply (traceability: every session records its rules version).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..data.models import GradingSession
from ..grading.engine import GradingRules, _grade_for_score

# Suggested criteria whose scale can be re-fitted (centering follows fixed share tables).
FITTED = ("corners", "edges", "surface")
CRITERIA = ("centering", "corners", "edges", "surface")
MIN_EXAMPLES = 20  # below this, a re-fitted scale would follow noise


@dataclass
class Example:
    session_id: int
    rules_version: str
    scores: dict[str, float]  # machine points per fitted criterion
    machine: dict[str, float]  # grade the machine proposed (or measured: centering)
    human: dict[str, float]  # grade finally kept
    final_grade: int
    reference_grade: float | None
    reference_company: str | None


@dataclass
class Dataset:
    examples: list[Example] = field(default_factory=list)
    excluded: dict[str, int] = field(default_factory=dict)


def _measure(gs: GradingSession, name: str, side: str | None = None) -> float | None:
    for m in gs.measurements:
        if m.name == name and (side is None or m.side == side):
            return m.value
    return None


def to_example(gs: GradingSession, rules: GradingRules) -> Example:
    sub = {s.criterion: s for s in gs.subgrades}
    human = {c: s.value for c, s in sub.items()}
    machine: dict[str, float] = {}
    if "centering" in sub:
        machine["centering"] = (sub["centering"].details or {}).get("auto_value", sub["centering"].value)
    scores: dict[str, float] = {}
    for criterion in ("corners", "edges"):
        sides = [_measure(gs, f"{criterion}_wear_score", s) for s in ("front", "back")]
        if all(v is not None for v in sides):
            scores[criterion] = sum(sides)
    surface = [_measure(gs, "surface_defect_score", s) for s in ("front", "back")]
    if all(v is not None for v in surface):
        back_weight = rules.surface_suggestion.back_weight if rules.surface_suggestion else 0.5
        scores["surface"] = surface[0] + back_weight * surface[1]
    for criterion in FITTED:
        suggested = _measure(gs, f"{criterion}_suggested_grade")
        if suggested is not None:
            machine[criterion] = suggested
    card = gs.card
    return Example(gs.id, gs.rules_version, scores, machine, human, gs.final_grade,
                   card.reference_grade, card.reference_company)


def collect(db: Session, rules: GradingRules) -> Dataset:
    data = Dataset(excluded={"simulated": 0, "test": 0, "no_calibration": 0})
    rows = db.scalars(select(GradingSession).where(GradingSession.state == "completed")).all()
    for gs in rows:
        if gs.simulated:
            data.excluded["simulated"] += 1
        elif gs.training_excluded:
            data.excluded["test"] += 1
        elif gs.calibration_id is None:
            # Uncalibrated captures (hand-held camera, before the machine was set up) are not
            # comparable with the machine's normal ones.
            data.excluded["no_calibration"] += 1
        else:
            data.examples.append(to_example(gs, rules))
    return data


def agreement(pairs: list[tuple[float, float]]) -> dict:
    """pairs = (machine, human). bias > 0: humans grade higher than the machine."""
    n = len(pairs)
    if not n:
        return {"n": 0, "exact": None, "within_1": None, "bias": None}
    return {
        "n": n,
        "exact": round(sum(m == h for m, h in pairs) / n, 3),
        "within_1": round(sum(abs(m - h) <= 1 for m, h in pairs) / n, 3),
        "bias": round(sum(h - m for m, h in pairs) / n, 2),
    }


def _isotonic_decreasing(values: list[float]) -> list[float]:
    """Pool-adjacent-violators: closest non-increasing sequence (least squares)."""
    blocks: list[list[float]] = []  # [mean, weight]
    for v in values:
        blocks.append([v, 1.0])
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            m2, w2 = blocks.pop()
            m1, w1 = blocks.pop()
            blocks.append([(m1 * w1 + m2 * w2) / (w1 + w2), w1 + w2])
    out: list[float] = []
    for mean, weight in blocks:
        out.extend([mean] * int(weight))
    return out


def fit_steps(pairs: list[tuple[float, float]], steps: list[dict]) -> list[dict]:
    """New `max_score` for each grade step from (points, human grade) pairs.

    The human grade is fitted as a non-increasing function of the points; each step keeps its
    grade and gets the highest score whose fitted grade still reaches it. Steps without any
    supporting example keep their threshold (pushed up only to stay increasing)."""
    pairs = sorted(pairs)
    fitted = _isotonic_decreasing([h for _, h in pairs])
    new: list[dict] = []
    previous = -1.0
    for step in sorted(steps, key=lambda s: -s["grade"]):
        reaching = [score for (score, _), f in zip(pairs, fitted) if f >= step["grade"] - 0.25]
        if not reaching:
            threshold = step["max_score"]
        elif len(reaching) == len(pairs):
            # No example below this grade: no evidence of where it ends, never tighten it.
            threshold = max(max(reaching), step["max_score"])
        else:
            threshold = max(reaching)
        threshold = max(threshold, previous)
        new.append({"max_score": float(round(threshold, 2)), "grade": step["grade"]})
        previous = threshold
    return sorted(new, key=lambda s: s["max_score"])


def _suggestion_rules(rules: GradingRules, criterion: str):
    return getattr(rules, f"{criterion}_suggestion")


def analyze(data: Dataset, rules: GradingRules) -> dict:
    """Statistics and per-criterion proposals for the administration screen."""
    report: dict = {"examples": len(data.examples), "excluded": data.excluded, "min_examples": MIN_EXAMPLES,
                    "rules_version": rules.version, "criteria": {}}
    for criterion in CRITERIA:
        pairs = [(e.machine[criterion], e.human[criterion]) for e in data.examples
                 if criterion in e.machine and criterion in e.human]
        entry = {"recorded": agreement(pairs), "proposal": None}
        suggestion = _suggestion_rules(rules, criterion) if criterion in FITTED else None
        if suggestion is not None:
            scored = [(e.scores[criterion], e.human[criterion]) for e in data.examples
                      if criterion in e.scores and criterion in e.human]
            current = [s.model_dump() for s in suggestion.steps]
            grade = lambda steps, score: _grade_for_score(  # noqa: E731
                [type(suggestion.steps[0])(**s) for s in steps], suggestion.fallback_grade, score)
            entry["current"] = agreement([(grade(current, s), h) for s, h in scored])
            if len(scored) >= MIN_EXAMPLES:
                proposed = fit_steps(scored, current)
                if proposed != sorted(current, key=lambda s: s["max_score"]):
                    entry["proposal"] = {
                        "steps": proposed,
                        "previous_steps": current,
                        "agreement": agreement([(grade(proposed, s), h) for s, h in scored]),
                    }
        report["criteria"][criterion] = entry
    ref = [(e.final_grade, e.reference_grade) for e in data.examples if e.reference_grade is not None]
    report["reference"] = agreement(ref)
    return report


def propose_rules(raw_rules: dict, report: dict, today: date | None = None) -> dict | None:
    """A new rules document with the proposed steps, or None if nothing to change."""
    changes = {c: e["proposal"]["steps"] for c, e in report["criteria"].items() if e.get("proposal")}
    if not changes:
        return None
    new = {**raw_rules}
    for criterion, steps in changes.items():
        key = f"{criterion}_suggestion"
        new[key] = {**raw_rules[key], "steps": steps}
    today = today or date.today()
    new["version"] = f"{today:%Y.%m.%d}-L{report['examples']}"
    new["learned_from"] = {"previous_version": raw_rules.get("version"), "examples": report["examples"],
                           "criteria": sorted(changes)}
    return new
