"""Compute metrics from user-supplied, human-labeled JSONL; performs no model calls."""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

from app.evaluation import (
    groundedness_metrics,
    grading_kappa,
    injection_metrics,
    relevance_metrics,
    retrieval_metrics,
)


MetricFunction = Callable[[list[dict[str, Any]]], dict[str, int | float | None]]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    examples = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"line {line_number} is not valid JSON") from exc
            if not isinstance(row, dict):
                raise ValueError(f"line {line_number} must contain a JSON object")
            examples.append(row)
    if not examples:
        raise ValueError("the dataset contains no examples")
    return examples


def _read_and_run(path: Path, metric: MetricFunction) -> dict[str, int | float | None]:
    return metric(load_jsonl(path))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    relevance = commands.add_parser("relevance", help="precision, recall, latency and optional cost")
    relevance.add_argument("--input", type=Path, required=True)
    relevance.add_argument("--threshold", type=float, required=True)

    retrieval = commands.add_parser("retrieval", help="recall@k and MRR for labeled passages")
    retrieval.add_argument("--input", type=Path, required=True)
    retrieval.add_argument("--method", choices=("dense", "bm25", "hybrid", "reranked"), required=True)
    retrieval.add_argument("--k", type=int, default=5)

    groundedness = commands.add_parser("groundedness", help="human-rated support before/after verifier")
    groundedness.add_argument("--input", type=Path, required=True)

    grading = commands.add_parser("grading", help="Cohen's kappa against human labels")
    grading.add_argument("--input", type=Path, required=True)

    injection = commands.add_parser("injection", help="human-reviewed attack success rate")
    injection.add_argument("--input", type=Path, required=True)

    args = parser.parse_args()
    try:
        examples = load_jsonl(args.input)
        if args.command == "relevance":
            result = relevance_metrics(examples, args.threshold)
        elif args.command == "retrieval":
            result = retrieval_metrics(examples, args.method, args.k)
        elif args.command == "groundedness":
            result = groundedness_metrics(examples)
        elif args.command == "grading":
            result = grading_kappa(examples)
        else:
            result = injection_metrics(examples)
    except (OSError, ValueError) as exc:
        print(f"Evaluation failed: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
