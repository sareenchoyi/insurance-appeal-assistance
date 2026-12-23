"""Upload the local SOP vectors to Pinecone and check retrieval through it.

Usage (from the repo root):
    python scripts/upsert_sops_pinecone.py
Needs PINECONE_API_KEY (and optionally PINECONE_INDEX) in .env, and the files made by
sop_chunking.py and embed_sops.py in data/cache/. Only vectors, IDs and light metadata are
sent. The chunk text is not uploaded.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from pinecone import Pinecone, ServerlessSpec

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"
MODEL = "BAAI/bge-m3"
DIMENSION = 1024
NAMESPACE = "synthetic"
TOP_K = 5


def wait_for(condition, what: str, seconds: int = 90) -> None:
    for _ in range(seconds):
        if condition():
            return
        time.sleep(1)
    sys.exit(f"Timed out waiting for {what}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="also run the retrieval test (loads the model)")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    key = os.getenv("PINECONE_API_KEY", "")
    if not key or key == "change-me":
        sys.exit("Set PINECONE_API_KEY in .env.")
    name = os.getenv("PINECONE_INDEX", "")
    if not name or name == "change-me":
        name = "sops-bge-m3-1024"

    chunks = {c["chunk_id"]: c for c in
              (json.loads(line) for line in (CACHE / "sop_chunks.jsonl").read_text(encoding="utf-8").splitlines())}
    ids = json.loads((CACHE / "sop_vector_ids.json").read_text(encoding="utf-8"))
    vectors = np.load(CACHE / "sop_vectors.npy")
    assert len(ids) == len(vectors) == sum(c["status"] == "active" for c in chunks.values())
    print(f"Local: {len(ids)} active vectors, dimension {vectors.shape[1]}")

    pc = Pinecone(api_key=key)
    if name not in pc.list_indexes().names():
        print(f"Creating index '{name}' (serverless, {DIMENSION} dimensions, cosine)")
        pc.create_index(name=name, dimension=DIMENSION, metric="cosine",
                        spec=ServerlessSpec(cloud="aws", region="us-east-1"))
    desc = pc.describe_index(name)
    if desc.dimension != DIMENSION or desc.metric != "cosine":
        sys.exit(f"Index '{name}' exists with dimension {desc.dimension}, metric {desc.metric}. Use a new name.")
    wait_for(lambda: pc.describe_index(name).status["ready"], "the index to be ready")
    index = pc.Index(name)

    # Compare with what is already in the index so only changed vectors are sent
    existing = [getattr(v, "id", v) for page in index.list(namespace=NAMESPACE) for v in page]
    stored_hash = {}
    for start in range(0, len(existing), 100):
        fetched = index.fetch(ids=existing[start:start + 100], namespace=NAMESPACE).vectors
        stored_hash.update({i: (v.metadata or {}).get("text_hash") for i, v in fetched.items()})
    to_send = [i for i, cid in enumerate(ids) if stored_hash.get(cid) != chunks[cid]["text_hash"]]
    records = [{
        "id": ids[i],
        "values": vectors[i].tolist(),
        "metadata": {k: chunks[ids[i]][k] for k in
                     ("doc_id", "version", "title", "status", "effective_date", "format", "locator", "text_hash")},
    } for i in to_send]
    for start in range(0, len(records), 50):
        index.upsert(vectors=records[start:start + 50], namespace=NAMESPACE)

    # Remove vectors that are no longer active chunks (edits, removals, superseded versions)
    stale = sorted(set(existing) - set(ids))
    if stale:
        index.delete(ids=stale, namespace=NAMESPACE)
    print(f"Pinecone: upserted {len(records)}, unchanged {len(ids) - len(records)}, deleted {len(stale)}")
    for label, group in (("upserted", [ids[i] for i in to_send]), ("deleted", stale)):
        if group:
            print(f"  {label}: {group}")

    def count() -> int:
        stats = index.describe_index_stats()
        return stats.namespaces.get(NAMESPACE, {}).get("vector_count", 0)
    wait_for(lambda: count() == len(ids), f"{len(ids)} vectors to appear")
    print(f"Pinecone index '{name}', namespace '{NAMESPACE}': {count()} vectors (local: {len(ids)})")

    if not args.test:
        return
    from sentence_transformers import SentenceTransformer
    # Retrieval through Pinecone, compared with local search
    spec = json.loads((ROOT / "evals" / "sop_expected.json").read_text(encoding="utf-8"))
    questions = spec["questions"] + spec["gap"]
    model = SentenceTransformer(MODEL, device="cpu")
    qvecs = model.encode([q["q"] for q in questions], normalize_embeddings=True)
    local = qvecs @ vectors.T

    hit1 = hit5 = same_top5 = 0
    scores = []
    print(f"\n{'Q':>3} {'rank1':5} {'top5':5} {'score':>6}  best chunk via Pinecone")
    for q, qv, row in zip(questions, qvecs, local):
        res = index.query(vector=qv.tolist(), top_k=TOP_K, namespace=NAMESPACE, include_metadata=True)
        top = [m["id"] for m in res["matches"]]
        local_top = [ids[i] for i in np.argsort(-row)[:TOP_K]]
        if "expect" in q:
            ranks = [top.index(e) + 1 for e in q["expect"] if e in top]
            hit1 += 1 in ranks
            hit5 += bool(ranks)
            same_top5 += top == local_top
            scores.append(res["matches"][0]["score"])
            print(f"{q['n']:>3} {'yes' if 1 in ranks else 'no':5} {'yes' if ranks else 'NO':5} "
                  f"{res['matches'][0]['score']:6.3f}  {top[0]}")
        else:
            gap = res["matches"][0]["score"]
            print(f"{q['n']:>3} {'gap':5} {'':5} {gap:6.3f}  {top[0]}")
    n = len(spec["questions"])
    print(f"\nVia Pinecone: expected chunk rank 1 for {hit1}/{n}, top {TOP_K} for {hit5}/{n}.")
    print(f"Same top-{TOP_K} order as the local search for {same_top5}/{n} questions.")
    print(f"Answerable top scores {min(scores):.3f} to {max(scores):.3f}; gap question {gap:.3f}.")
    meta = index.fetch(ids=[ids[0]], namespace=NAMESPACE).vectors[ids[0]].metadata
    print(f"Metadata stored for {ids[0]}: {sorted(meta)} (no chunk text)")


if __name__ == "__main__":
    main()
