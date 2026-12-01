import assert from "node:assert/strict";
import test from "node:test";
import { cosineSimilarity } from "./relevance-math.js";

test("cosine similarity recognizes aligned and orthogonal embeddings", () => {
  assert.equal(cosineSimilarity([1, 0], [1, 0]), 1);
  assert.equal(cosineSimilarity([1, 0], [0, 1]), 0);
});

test("cosine similarity rejects invalid embeddings", () => {
  assert.throws(() => cosineSimilarity([], []), TypeError);
  assert.throws(() => cosineSimilarity([1], [1, 2]), TypeError);
  assert.throws(() => cosineSimilarity([0, 0], [1, 0]), TypeError);
  assert.throws(() => cosineSimilarity([Number.NaN], [1]), TypeError);
});
