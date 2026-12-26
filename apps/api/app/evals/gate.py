"""The regression gate's rule (task 6.2, plan §11.2): a run's metrics
against a committed baseline, with a tolerance.

Pure: metrics in, reasons out. The gate itself is a test
(`tests/test_eval_gate.py`) that runs the fixture suite and fails the
build when this returns anything.

A baseline is the floor, not the target. When a change makes the numbers
better, raise the baseline in the same change, or the gain is unprotected.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.evals.suite import FIXTURES_DIR
from app.schemas.evals import QUESTION_KINDS

#: How far below its baseline a metric may fall before the build fails.
#: One case of a 15-case suite is 0.067, so this allows rounding noise and
#: nothing else.
DEFAULT_TOLERANCE = 0.02

#: The measures the gate watches: (where in a run's metrics, its name).
WATCHED: tuple[tuple[tuple[str, ...], str], ...] = (
    (("pass_rate",), "pass rate"),
    (("retrieval", "recall"), "retrieval recall"),
    (("retrieval", "mrr"), "retrieval MRR"),
    (("retrieval", "ndcg"), "retrieval nDCG"),
    # KG-0: every labelled source found, and retrieval over the whole answer.
    (("retrieval", "all_required"), "complete retrieval"),
    (("retrieval_turn", "recall"), "answer-level recall"),
    (("retrieval_turn", "all_required"), "answer-level complete retrieval"),
)

#: The same rule for each kind of question (KG-0), under `by_kind`: so a
#: change that helps multi-hop questions can't hide that it hurt single-fact
#: ones. Only where both runs had enough cases of the kind (neither is
#: `few`): one case of five is 0.2, which is noise, not a regression.
KIND_WATCHED: tuple[tuple[tuple[str, ...], str], ...] = (
    (("pass_rate",), "pass rate"),
    (("retrieval", "recall"), "retrieval recall"),
    (("retrieval_turn", "recall"), "answer-level recall"),
    (("retrieval_turn", "all_required"), "answer-level complete retrieval"),
)


@dataclass
class Baseline:
    suite: str
    metrics: dict[str, Any]
    tolerance: float = DEFAULT_TOLERANCE
    #: How many cases the numbers were measured over.
    cases: int = 0


def load_baseline(path: str | Path) -> Baseline:
    p = Path(path)
    if not p.is_absolute() and not p.exists():
        p = FIXTURES_DIR / p
    raw = json.loads(p.read_text(encoding="utf-8"))
    return Baseline(
        suite=str(raw["suite"]),
        metrics=dict(raw["metrics"]),
        tolerance=float(raw.get("tolerance", DEFAULT_TOLERANCE)),
        cases=int(raw.get("cases", 0)),
    )


def _at(metrics: Mapping[str, Any], path: tuple[str, ...]) -> float | None:
    value: Any = metrics
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return float(value) if isinstance(value, int | float) else None


def _kind(metrics: Mapping[str, Any], kind: str) -> Mapping[str, Any] | None:
    found = (metrics.get("by_kind") or {}).get(kind)
    return found if isinstance(found, Mapping) else None


def _fallen(
    metrics: Mapping[str, Any],
    floors: Mapping[str, Any],
    watched: tuple[tuple[tuple[str, ...], str], ...],
    tolerance: float,
) -> list[str]:
    reasons: list[str] = []
    for path, name in watched:
        floor = _at(floors, path)
        if floor is None:
            continue
        now = _at(metrics, path)
        if now is None:
            reasons.append(f"{name} was not measured (baseline {floor:.4f})")
        elif now < floor - tolerance:
            reasons.append(
                f"{name} fell to {now:.4f} from a baseline of {floor:.4f} "
                f"(allowed drop {tolerance:.2f})"
            )
    return reasons


def regressions(metrics: Mapping[str, Any], baseline: Baseline) -> list[str]:
    """Why this run fails the gate; empty when it passes.

    - A watched metric fell more than the tolerance below its baseline.
    - A metric the baseline has is missing from the run: a measure that
      silently stopped being taken is a regression, not a pass.
    - Either of those for one kind of question (`KIND_WATCHED`).
    - A case errored: the turn itself broke.
    - The suite shrank: deleting the failing case is not a fix.
    """
    reasons = _fallen(metrics, baseline.metrics, WATCHED, baseline.tolerance)
    for kind, label in QUESTION_KINDS.items():
        before, now = _kind(baseline.metrics, kind), _kind(metrics, kind)
        if before is None or before.get("few") or (now is not None and now.get("few")):
            continue
        watched = tuple((path, f"{label}: {name}") for path, name in KIND_WATCHED)
        reasons += _fallen(now or {}, before, watched, baseline.tolerance)
    errors = int(metrics.get("errors") or 0)
    if errors:
        reasons.append(f"{errors} case(s) ended in an error")
    ran = int(metrics.get("cases") or 0)
    if ran < baseline.cases:
        reasons.append(f"only {ran} of the baseline's {baseline.cases} cases ran")
    return reasons


__all__ = [
    "DEFAULT_TOLERANCE",
    "KIND_WATCHED",
    "WATCHED",
    "Baseline",
    "load_baseline",
    "regressions",
]
