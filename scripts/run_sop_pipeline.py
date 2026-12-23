"""Run the whole SOP pipeline: chunk -> embed -> Pinecone -> SQL. Safe to rerun; only changes are applied.

Usage (from the repo root): python scripts/run_sop_pipeline.py
Set SOPS_DIR to read documents from another folder.
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STEPS = [
    ("1 chunk", ["sop_chunking.py", "--out", "data/cache/sop_chunks.jsonl"]),
    ("2 embed", ["embed_sops.py"]),
    ("3 pinecone", ["upsert_sops_pinecone.py"]),
    ("4 sql", ["load_sops_sql.py"]),
]
NOISE = ("Loading weights", "Fetching", "it/s]", "Warning", "warn")


def main() -> None:
    env = {**os.environ, "HF_HUB_DISABLE_SYMLINKS_WARNING": "1", "PYTHONWARNINGS": "ignore"}
    for name, command in STEPS:
        print(f"== {name}")
        result = subprocess.run([sys.executable, "-W", "ignore", str(HERE / command[0]), *command[1:]],
                                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
        for line in (result.stdout + result.stderr).splitlines():
            if line.strip() and not any(n in line for n in NOISE):
                print("   " + line)
        if result.returncode != 0:
            sys.exit(f"Step '{name}' failed (exit {result.returncode}). Later steps were not run.")


if __name__ == "__main__":
    main()
