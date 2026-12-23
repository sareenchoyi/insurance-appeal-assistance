"""Embed the active SOP chunks with a local model and test retrieval. Nothing leaves this machine
except the one-time model download from Hugging Face.

Usage (from the repo root):
    python scripts/embed_sops.py
Reads data/cache/sop_chunks.jsonl (made by sop_chunking.py). Writes data/cache/sop_vectors.npy
and data/cache/sop_vector_ids.json.
"""
import json
import time
from pathlib import Path

import numpy as np
from sentence_transformers import SentenceTransformer

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"
MODEL = "BAAI/bge-m3"
TOP_K = 5


def main() -> None:
    chunks = [json.loads(line) for line in (CACHE / "sop_chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    active = [c for c in chunks if c["status"] == "active"]
    print(f"Chunks: {len(chunks)} total, {len(active)} active (only active ones are embedded)")

    t0 = time.time()
    model = SentenceTransformer(MODEL, device="cpu")
    print(f"Loaded {MODEL} in {time.time() - t0:.0f}s, dimension {model.get_sentence_embedding_dimension()}")

    t0 = time.time()
    vectors = model.encode([c["text"] for c in active], normalize_embeddings=True, batch_size=8)
    print(f"Embedded {len(active)} chunks in {time.time() - t0:.1f}s, shape {vectors.shape}")
    np.save(CACHE / "sop_vectors.npy", vectors)
    ids = [c["chunk_id"] for c in active]
    (CACHE / "sop_vector_ids.json").write_text(json.dumps(ids), encoding="utf-8")

    # Retrieval test against the hand-written expected chunks
    spec = json.loads((ROOT / "evals" / "sop_expected.json").read_text(encoding="utf-8"))
    questions = spec["questions"] + spec["gap"]
    qvecs = model.encode([q["q"] for q in questions], normalize_embeddings=True)
    scores = qvecs @ vectors.T  # cosine similarity, because vectors are normalised

    hit1 = hit5 = 0
    answer_top_scores = []
    print(f"\n{'Q':>3} {'rank1':5} {'top5':5} {'score':>6}  question -> best chunk")
    for q, row in zip(questions, scores):
        order = np.argsort(-row)[:TOP_K]
        top_ids = [ids[i] for i in order]
        if "expect" in q:
            ranks = [top_ids.index(e) + 1 for e in q["expect"] if e in top_ids]
            ok1, ok5 = (1 in ranks), bool(ranks)
            hit1 += ok1
            hit5 += ok5
            answer_top_scores.append(row[order[0]])
            print(f"{q['n']:>3} {'yes' if ok1 else 'no':5} {'yes' if ok5 else 'NO':5} {row[order[0]]:6.3f}  "
                  f"{q['q'][:48]:48} -> {top_ids[0]}")
            if not ok5:
                print(f"      expected one of {q['expect']}; got {top_ids}")
        else:
            print(f"{q['n']:>3} {'gap':5} {'':5} {row[order[0]]:6.3f}  {q['q'][:48]:48} -> {top_ids[0]}")
            gap_score = row[order[0]]
    n = len(spec["questions"])
    print(f"\nExpected chunk is rank 1 for {hit1}/{n} questions, in the top {TOP_K} for {hit5}/{n}.")
    print(f"Top score on answerable questions: min {min(answer_top_scores):.3f}, max {max(answer_top_scores):.3f}. "
          f"Gap question top score: {gap_score:.3f}.")


if __name__ == "__main__":
    main()
