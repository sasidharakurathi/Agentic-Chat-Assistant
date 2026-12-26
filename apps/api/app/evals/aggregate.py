"""A case's verdict, and a run's metrics from its cases (task 6.1).

Pure functions over the stored `scores` of each result, so a run's numbers
can always be rebuilt from its rows and are exactly testable.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.evals.judge import DIMENSIONS
from app.schemas.evals import MIN_CASES_PER_KIND, QUESTION_KINDS


def verdict(scores: Mapping[str, Any], error: str | None) -> bool:
    """Did the case pass? The turn must have finished, every check the case
    asked for must hold, and, when the judge graded it, the judge must
    agree. A case that asked for nothing passes by finishing."""
    if error:
        return False
    if any(not c.get("passed") for c in scores.get("checks") or []):
        return False
    judged = scores.get("judge")
    return not (isinstance(judged, Mapping) and judged.get("passed") is False)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _judge_metrics(judged: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not judged:
        return None
    out: dict[str, Any] = {"judged": len(judged)}
    for name in DIMENSIONS:
        scores = [float(j[name]["score"]) for j in judged if isinstance(j.get(name), Mapping)]
        out[name] = _mean(scores)
    return out


def _share(scored: list[Mapping[str, Any]], key: str) -> float | None:
    """How many of the cases that measured `key` had it true. A run from
    before the measure existed has none, and reports None, not 0."""
    return _mean([1.0 if s[key] else 0.0 for s in scored if key in s])


def _retrieval_metrics(scored: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not scored:
        return None
    return {
        "cases": len(scored),
        "recall": _mean([float(s["recall"]) for s in scored]),
        "mrr": _mean([float(s["reciprocal_rank"]) for s in scored]),
        "ndcg": _mean([float(s["ndcg"]) for s in scored]),
        # Questions where every labelled source came back (KG-0).
        "all_required": _share(scored, "all_required"),
        # Questions where nothing relevant surfaced at all.
        "missed": sum(1 for s in scored if not s.get("hit")),
    }


def _turn_metrics(scored: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Retrieval over each whole answer (KG-0): no rank, so no MRR or nDCG."""
    if not scored:
        return None
    return {
        "cases": len(scored),
        "recall": _mean([float(s["recall"]) for s in scored]),
        "all_required": _share(scored, "all_required"),
        "missed": sum(1 for s in scored if not s.get("hit")),
    }


def _scored(rows: list[Mapping[str, Any]], key: str) -> list[Mapping[str, Any]]:
    return [
        r["scores"][key]
        for r in rows
        # One that couldn't be scored carries only an "error".
        if isinstance(r["scores"].get(key), Mapping) and "recall" in r["scores"][key]
    ]


def _outcome(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """How a set of cases did: the whole run's numbers, or one kind's."""
    judged = [r["scores"]["judge"] for r in rows if isinstance(r["scores"].get("judge"), Mapping)]
    passed = sum(1 for r in rows if r["passed"])
    return {
        "cases": len(rows),
        "passed": passed,
        "pass_rate": round(passed / len(rows), 4) if rows else None,
        "judge": _judge_metrics([j for j in judged if "error" not in j]),
        "retrieval": _retrieval_metrics(_scored(rows, "retrieval")),
        "retrieval_turn": _turn_metrics(_scored(rows, "retrieval_turn")),
    }


def _by_kind(rows: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Each kind of question on its own (KG-0), in `QUESTION_KINDS` order;
    None when no case says what kind it is. `few`: too few cases of the kind
    for its numbers to mean much."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        kind = r["scores"].get("kind")
        if isinstance(kind, str) and kind:
            groups.setdefault(kind, []).append(r)
    if not groups:
        return None
    order = [k for k in QUESTION_KINDS if k in groups] + sorted(set(groups) - set(QUESTION_KINDS))
    return {
        kind: {**_outcome(groups[kind]), "few": len(groups[kind]) < MIN_CASES_PER_KIND}
        for kind in order
    }


def summarize(results: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """`results`: each case's `{"scores", "passed", "error"}`. Averages are
    over the cases a measure applied to, not over the whole suite: a suite
    with two labelled questions reports retrieval over two."""
    rows = list(results)
    checks = [c for r in rows for c in (r["scores"].get("checks") or [])]
    judged = [r["scores"]["judge"] for r in rows if isinstance(r["scores"].get("judge"), Mapping)]
    whole = _outcome(rows)
    return {
        "cases": whole["cases"],
        "passed": whole["passed"],
        "failed": whole["cases"] - whole["passed"],
        "errors": sum(1 for r in rows if r.get("error")),
        "pass_rate": whole["pass_rate"],
        "checks": {"total": len(checks), "passed": sum(1 for c in checks if c.get("passed"))},
        "judge": whole["judge"],
        "judge_errors": sum(1 for j in judged if "error" in j),
        "retrieval": whole["retrieval"],
        "retrieval_turn": whole["retrieval_turn"],
        "by_kind": _by_kind(rows),
    }


__all__ = ["summarize", "verdict"]
