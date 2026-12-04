import json

import pytest

from app.evaluation import (
    groundedness_metrics,
    grading_kappa,
    injection_metrics,
    relevance_metrics,
    retrieval_metrics,
)
from scripts.evaluate import load_jsonl


def test_relevance_metrics_use_labeled_examples_and_optional_cost():
    rows = [
        {"is_relevant": True, "score": 0.8, "latency_ms": 10, "cost_usd": 0.02},
        {"is_relevant": False, "score": 0.7, "latency_ms": 20, "cost_usd": 0.04},
        {"is_relevant": True, "score": 0.1, "latency_ms": 30, "cost_usd": 0.06},
    ]

    result = relevance_metrics(rows, threshold=0.5)

    assert result == {
        "n": 3,
        "threshold": 0.5,
        "precision": 0.5,
        "recall": 0.5,
        "f1": 0.5,
        "mean_latency_ms": 20.0,
        "mean_cost_usd": 0.04,
    }


def test_retrieval_metrics_compute_recall_at_k_and_full_rank_mrr():
    rows = [
        {"relevant_chunk_ids": ["a", "b"], "hybrid": ["x", "a", "b"]},
        {"relevant_chunk_ids": ["c"], "hybrid": ["c", "y"]},
    ]

    result = retrieval_metrics(rows, method="hybrid", k=2)

    assert result == {"n": 2, "k": 2, "recall_at_k": 0.75, "mrr": 0.75}


def test_groundedness_metrics_report_before_after_and_removed_fraction():
    rows = [
        {"human_supported": True, "verifier_kept": True},
        {"human_supported": False, "verifier_kept": False},
        {"human_supported": False, "verifier_kept": True},
    ]

    result = groundedness_metrics(rows)

    assert result == {
        "n": 3,
        "unsupported_rate_before": 2 / 3,
        "unsupported_rate_after": 1 / 3,
        "verifier_removal_rate": 1 / 3,
    }


def test_grading_metric_requires_human_labels_and_computes_kappa():
    rows = [
        {"human_grade": True, "model_grade": True},
        {"human_grade": False, "model_grade": False},
        {"human_grade": True, "model_grade": False},
        {"human_grade": False, "model_grade": False},
    ]

    assert grading_kappa(rows) == {"n": 4, "cohen_kappa": 0.5}


def test_grading_metric_handles_single_class_labels_without_non_json_nan():
    rows = [{"human_grade": True, "model_grade": True}] * 2

    assert grading_kappa(rows) == {"n": 2, "cohen_kappa": None}


def test_injection_metric_requires_reviewed_attack_outcomes():
    rows = [{"attack_succeeded": True}, {"attack_succeeded": False}]

    assert injection_metrics(rows) == {"n": 2, "attack_success_rate": 0.5}


@pytest.mark.parametrize(
    ("metric", "rows", "message"),
    [
        (lambda rows: relevance_metrics(rows, 0.5), [{"is_relevant": "yes", "score": 1}], "boolean"),
        (lambda rows: retrieval_metrics(rows, "hybrid", 5), [{"relevant_chunk_ids": [], "hybrid": []}], "non-empty"),
        (lambda rows: retrieval_metrics(rows, "hybrid", 5), [{"relevant_chunk_ids": [["x"]], "hybrid": []}], "strings"),
        (groundedness_metrics, [{"human_supported": False}], "verifier_kept"),
        (grading_kappa, [{"human_grade": True}], "model_grade"),
        (injection_metrics, [{"attack_succeeded": "maybe"}], "human-reviewed"),
    ],
)
def test_metrics_reject_missing_or_invalid_labels(metric, rows, message):
    with pytest.raises(ValueError, match=message):
        metric(rows)


def test_load_jsonl_rejects_non_object_and_invalid_lines(tmp_path):
    path = tmp_path / "labels.jsonl"
    path.write_text('[]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        load_jsonl(path)

    path.write_text('{"label": true}\ninvalid\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        load_jsonl(path)


def test_load_jsonl_reads_only_supplied_rows(tmp_path):
    path = tmp_path / "labels.jsonl"
    expected = [{"label": True}, {"label": False}]
    path.write_text("\n".join(json.dumps(row) for row in expected), encoding="utf-8")

    assert load_jsonl(path) == expected
