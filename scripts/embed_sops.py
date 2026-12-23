"""Embed the active SOP chunks with a local model. Only chunks whose text changed are embedded.
Nothing leaves this machine except the one-time model download from Hugging Face.

Usage (from the repo root):
    python scripts/embed_sops.py            # embed new or changed chunks
    python scripts/embed_sops.py --test     # also run the retrieval test (loads the model)
Reads data/cache/sop_chunks.jsonl (made by sop_chunking.py). Writes data/cache/sop_vectors.npy,
sop_vector_ids.json and the embedding cache sop_embed_cache.npz (vectors keyed by text hash).
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"
MODEL = "BAAI/bge-m3"
TOP_K = 5
_model = None


def get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        t0 = time.time()
        _model = SentenceTransformer(MODEL, device="cpu")
        print(f"Loaded {MODEL} in {time.time() - t0:.0f}s, dimension {_model.get_sentence_embedding_dimension()}")
    return _model


def load_cache() -> dict[str, np.ndarray]:
    path = CACHE / "sop_embed_cache.npz"
    if not path.exists():
        return {}
    data = np.load(path, allow_pickle=False)
    return dict(zip(data["hashes"].tolist(), data["vectors"]))


def save_cache(cache: dict[str, np.ndarray]) -> None:
    hashes = sorted(cache)
    np.savez(CACHE / "sop_embed_cache.npz", hashes=np.array(hashes), vectors=np.stack([cache[h] for h in hashes]))


def retrieval_test(ids: list[str], vectors: np.ndarray) -> None:
    spec = json.loads((ROOT / "evals" / "sop_expected.json").read_text(encoding="utf-8"))
    questions = spec["questions"] + spec["gap"]
    qvecs = get_model().encode([q["q"] for q in questions], normalize_embeddings=True)
    scores = qvecs @ vectors.T  # cosine similarity, because vectors are normalised
    hit1 = hit5 = 0
    answer_top_scores = []
    gap_score = 0.0
    print(f"\n{'Q':>3} {'rank1':5} {'top5':5} {'score':>6}  question -> best chunk")
    for q, row in zip(questions, scores):
        order = np.argsort(-row)[:TOP_K]
        top_ids = [ids[i] for i in order]
        if "expect" in q:
            ranks = [top_ids.index(e) + 1 for e in q["expect"] if e in top_ids]
            hit1 += 1 in ranks
            hit5 += bool(ranks)
            answer_top_scores.append(row[order[0]])
            print(f"{q['n']:>3} {'yes' if 1 in ranks else 'no':5} {'yes' if ranks else 'NO':5} {row[order[0]]:6.3f}  "
                  f"{q['q'][:48]:48} -> {top_ids[0]}")
        else:
            gap_score = row[order[0]]
            print(f"{q['n']:>3} {'gap':5} {'':5} {gap_score:6.3f}  {q['q'][:48]:48} -> {top_ids[0]}")
    n = len(spec["questions"])
    print(f"\nExpected chunk is rank 1 for {hit1}/{n} questions, in the top {TOP_K} for {hit5}/{n}.")
    print(f"Top score on answerable questions: min {min(answer_top_scores):.3f}, max {max(answer_top_scores):.3f}. "
          f"Gap question top score: {gap_score:.3f}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="run the retrieval test as well")
    args = parser.parse_args()

    chunks = [json.loads(line) for line in (CACHE / "sop_chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    active = [c for c in chunks if c["status"] == "active"]
    cache = load_cache()
    missing = [c for c in active if c["text_hash"] not in cache]
    print(f"Chunks: {len(chunks)} total, {len(active)} active (only active ones are embedded)")
    if missing:
        t0 = time.time()
        new = get_model().encode([c["text"] for c in missing], normalize_embeddings=True, batch_size=8)
        for c, v in zip(missing, new):
            cache[c["text_hash"]] = v
        save_cache(cache)
        print(f"Embedded {len(missing)} new chunks in {time.time() - t0:.1f}s: {[c['chunk_id'] for c in missing]}")
    else:
        print("Embedded 0 new chunks")
    print(f"Reused {len(active) - len(missing)} cached vectors")

    vectors = np.stack([cache[c["text_hash"]] for c in active])
    ids = [c["chunk_id"] for c in active]
    np.save(CACHE / "sop_vectors.npy", vectors)
    (CACHE / "sop_vector_ids.json").write_text(json.dumps(ids), encoding="utf-8")
    print(f"Vectors ready: {vectors.shape}")
    if args.test:
        retrieval_test(ids, vectors)


if __name__ == "__main__":
    main()
