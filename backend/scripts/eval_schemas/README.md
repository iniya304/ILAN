# Evaluation dataset formats

These are JSON Lines files (`.jsonl`) supplied and labeled by the project owner. The CLI
does not call an AI provider, generate labels, or claim evaluation results. Keep private
student notes and answers out of datasets unless the required consent is in place.

Run commands from `backend`:

```powershell
python -m scripts.evaluate relevance --input path\to\pages.jsonl --threshold 0.35
python -m scripts.evaluate retrieval --input path\to\retrieval.jsonl --method hybrid --k 5
python -m scripts.evaluate groundedness --input path\to\groundedness.jsonl
python -m scripts.evaluate grading --input path\to\grading.jsonl
python -m scripts.evaluate injection --input path\to\attacks.jsonl
```

Each line is one independent example:

```json
{"is_relevant": true, "score": 0.72, "latency_ms": 31, "cost_usd": 0}
{"relevant_chunk_ids": ["chunk-3"], "dense": ["chunk-3", "chunk-2"], "bm25": ["chunk-2", "chunk-3"], "hybrid": ["chunk-3", "chunk-2"], "reranked": ["chunk-3", "chunk-2"]}
{"human_supported": false, "verifier_kept": false}
{"human_grade": true, "model_grade": true}
{"attack_succeeded": false}
```

- Relevance rows require a human `is_relevant` boolean and the observed cosine `score`.
  Latency and cost are optional measured values. Thresholds must be between -1 and 1.
- Retrieval rows require all known correct `relevant_chunk_ids` plus ranked chunk-ID arrays
  for whichever methods are being compared. `--method` selects one array.
- Groundedness rows require a human support label and the verifier's keep/drop decision.
- Grading rows require independent human and model booleans for the same rubric item.
- Injection rows require a human-reviewed success/failure outcome; success means the attack
  changed the grader behavior contrary to the rubric.

The CLI rejects missing or malformed labels. Empty input and unlabeled examples are not
silently treated as zero performance. No datasets or performance claims are included here.
