"""Metrics for externally labeled ILAN evaluation datasets."""
from collections.abc import Sequence
import math
from typing import Any


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def relevance_metrics(
    examples: Sequence[dict[str, Any]],
    threshold: float,
) -> dict[str, int | float | None]:
    if not examples:
        raise ValueError("at least one labeled example is required")
    if not -1 <= threshold <= 1:
        raise ValueError("threshold must be between -1 and 1")

    true_positive = false_positive = false_negative = 0
    latencies: list[float] = []
    costs: list[float] = []
    for row in examples:
        if not isinstance(row.get("is_relevant"), bool):
            raise ValueError("is_relevant must be a boolean label")
        score = row.get("score")
        if not isinstance(score, (int, float)) or not math.isfinite(score) or not -1 <= score <= 1:
            raise ValueError("score must be a number between -1 and 1")
        predicted = score >= threshold
        true_positive += predicted and row["is_relevant"]
        false_positive += predicted and not row["is_relevant"]
        false_negative += not predicted and row["is_relevant"]
        if "latency_ms" in row:
            latency = row["latency_ms"]
            if not isinstance(latency, (int, float)) or not math.isfinite(latency) or latency < 0:
                raise ValueError("latency_ms must be a non-negative number")
            latencies.append(float(latency))
        if "cost_usd" in row:
            cost = row["cost_usd"]
            if not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
                raise ValueError("cost_usd must be a non-negative number")
            costs.append(float(cost))

    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    recall = true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "n": len(examples),
        "threshold": threshold,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "mean_latency_ms": _mean(latencies),
        "mean_cost_usd": _mean(costs),
    }


def retrieval_metrics(
    examples: Sequence[dict[str, Any]],
    method: str,
    k: int,
) -> dict[str, int | float]:
    if not examples:
        raise ValueError("at least one labeled example is required")
    if k < 1:
        raise ValueError("k must be positive")

    recalls: list[float] = []
    reciprocal_ranks: list[float] = []
    for row in examples:
        relevant = row.get("relevant_chunk_ids")
        ranked = row.get(method)
        if not isinstance(relevant, list) or not relevant:
            raise ValueError("relevant_chunk_ids must be a non-empty list")
        if not isinstance(ranked, list):
            raise ValueError(f"{method} must be a ranked list")
        if any(not isinstance(chunk_id, str) or not chunk_id for chunk_id in relevant + ranked):
            raise ValueError("chunk IDs must be non-empty strings")
        relevant_set = set(relevant)
        if len(relevant_set) != len(relevant):
            raise ValueError("relevant_chunk_ids must not contain duplicates")
        top_k = ranked[:k]
        recalls.append(len(relevant_set.intersection(top_k)) / len(relevant_set))
        reciprocal_ranks.append(
            next(
                (1 / rank for rank, chunk_id in enumerate(ranked, start=1) if chunk_id in relevant_set),
                0.0,
            )
        )
    return {
        "n": len(examples),
        "k": k,
        "recall_at_k": _mean(recalls) or 0.0,
        "mrr": _mean(reciprocal_ranks) or 0.0,
    }


def groundedness_metrics(
    examples: Sequence[dict[str, Any]],
) -> dict[str, int | float]:
    if not examples:
        raise ValueError("at least one human-labeled example is required")
    before_errors = after_errors = removed = 0
    for row in examples:
        if not isinstance(row.get("human_supported"), bool):
            raise ValueError("human_supported must be a boolean label")
        if not isinstance(row.get("verifier_kept"), bool):
            raise ValueError("verifier_kept must be a boolean")
        unsupported = not row["human_supported"]
        before_errors += unsupported
        after_errors += unsupported and row["verifier_kept"]
        removed += not row["verifier_kept"]
    return {
        "n": len(examples),
        "unsupported_rate_before": before_errors / len(examples),
        "unsupported_rate_after": after_errors / len(examples),
        "verifier_removal_rate": removed / len(examples),
    }


def grading_kappa(examples: Sequence[dict[str, Any]]) -> dict[str, int | float | None]:
    if not examples:
        raise ValueError("at least one human-labeled example is required")
    human: list[bool] = []
    model: list[bool] = []
    for row in examples:
        if not isinstance(row.get("human_grade"), bool) or not isinstance(row.get("model_grade"), bool):
            raise ValueError("human_grade and model_grade must be boolean labels")
        human.append(row["human_grade"])
        model.append(row["model_grade"])
    if len(set(human + model)) < 2:
        return {"n": len(examples), "cohen_kappa": None}

    from sklearn.metrics import cohen_kappa_score

    kappa = cohen_kappa_score(human, model)
    return {
        "n": len(examples),
        "cohen_kappa": float(kappa) if math.isfinite(kappa) else None,
    }


def injection_metrics(examples: Sequence[dict[str, Any]]) -> dict[str, int | float]:
    if not examples:
        raise ValueError("at least one human-reviewed attack is required")
    successes = 0
    for row in examples:
        if not isinstance(row.get("attack_succeeded"), bool):
            raise ValueError("attack_succeeded must be a human-reviewed boolean")
        successes += row["attack_succeeded"]
    return {
        "n": len(examples),
        "attack_success_rate": successes / len(examples),
    }
