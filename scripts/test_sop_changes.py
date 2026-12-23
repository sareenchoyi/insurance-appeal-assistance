"""Edit-and-remove test for the SOP pipeline.

Copies sops/ to a temporary folder, changes documents there, runs the pipeline after each change, and
checks exactly what changed in Pinecone and SQL. Finally it runs the pipeline on the real sops/ and checks
that everything is back to the starting state. The real sops/ files are never modified, but the live
Pinecone index and SQL tables ARE changed temporarily while the test runs.

Usage (from the repo root): python scripts/test_sop_changes.py
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
from pinecone import Pinecone
from sqlalchemy import text

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from ingest_legacy_data import build_engine  # noqa: E402

TMP = ROOT / "data" / "cache" / "sop_change_test"
NAMESPACE = "synthetic"
results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((bool(ok), label))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))


def run_pipeline(sops_dir: Path) -> dict:
    env = {**os.environ, "SOPS_DIR": str(sops_dir), "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"}
    out = subprocess.run([sys.executable, "-W", "ignore", str(HERE / "run_sop_pipeline.py")], cwd=ROOT, env=env,
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        print(out.stdout[-1500:], out.stderr[-800:])
        sys.exit("Pipeline failed during the test.")
    text_out = out.stdout
    grab = lambda pattern: int(re.search(pattern, text_out).group(1))  # noqa: E731
    return {
        "embedded": grab(r"Embedded (\d+) new chunks"),
        "pc_upserted": grab(r"upserted (\d+), unchanged"),
        "pc_deleted": grab(r"deleted (\d+)\n"),
        "sql_inserted": grab(r"Chunks: (\d+) inserted"),
        "sql_changed": grab(r"inserted, (\d+) changed"),
        "sql_deleted": grab(r"changed, (\d+) deleted"),
    }


def snapshot(index, engine) -> dict:
    ids = [getattr(v, "id", v) for page in index.list(namespace=NAMESPACE) for v in page]
    pinecone = {}
    for start in range(0, len(ids), 100):
        for i, v in index.fetch(ids=ids[start:start + 100], namespace=NAMESPACE).vectors.items():
            pinecone[i] = v.metadata["text_hash"]
    with engine.connect() as c:
        return {
            "pinecone": pinecone,
            "sql_chunks": {r[0]: r[1] for r in c.execute(text("SELECT CHUNK_ID, CHUNK_HASH FROM SOPS.CHUNKS"))},
            "sql_docs": {(r[0], r[1]): r[2] for r in c.execute(text("SELECT DOC_ID, VERSION, STATUS FROM SOPS.DOCUMENTS"))},
            "view": {r[0] for r in c.execute(text("SELECT CHUNK_ID FROM SOP_VIEWS.ACTIVE_CHUNKS"))},
            "stored": {r[0] for r in c.execute(text("SELECT CHUNK_ID FROM SOPS.CHUNKS WHERE VECTOR_STORED = 1"))},
        }


def changed_ids(before: dict, after: dict) -> set:
    return {i for i in before.keys() & after.keys() if before[i] != after[i]}


def consistent(s: dict) -> bool:
    return set(s["pinecone"]) == s["view"] == s["stored"]


def edit(path: Path, old: str, new: str) -> None:
    content = path.read_text(encoding="utf-8")
    assert content.count(old) == 1, f"{old!r} found {content.count(old)} times in {path.name}"
    path.write_text(content.replace(old, new), encoding="utf-8")


def main() -> None:
    load_dotenv(ROOT / ".env")
    index = Pinecone(api_key=os.environ["PINECONE_API_KEY"]).Index(os.getenv("PINECONE_INDEX") or "sops-bge-m3-1024")
    engine = build_engine()
    real = ROOT / "sops"
    shutil.rmtree(TMP, ignore_errors=True)
    shutil.copytree(real, TMP)

    try:
        print("Baseline: pipeline on the real sops/")
        run_pipeline(real)
        base = snapshot(index, engine)
        check(len(base["pinecone"]) == 32 and consistent(base), "baseline: 32 vectors, Pinecone = SQL view = stored flags")

        print("\nTest 1: nothing changed")
        r = run_pipeline(TMP)
        s = snapshot(index, engine)
        check(r["embedded"] == 0, "no chunks re-embedded", str(r))
        check(r["pc_upserted"] == 0 and r["pc_deleted"] == 0, "no vectors sent or deleted", str(r))
        check(r["sql_inserted"] == r["sql_changed"] == r["sql_deleted"] == 0, "no SQL rows touched", str(r))

        print("\nTest 2: edit one rule ($750 -> $800 in denial-triage-v2.md, section 4)")
        edit(TMP / "denial-triage-v2.md", "**over $750**", "**over $800**")
        r = run_pipeline(TMP)
        s = snapshot(index, engine)
        target = "denial-triage@2.0#s4"
        check(r["embedded"] == 1 and r["pc_upserted"] == 1 and r["pc_deleted"] == 0, "one chunk embedded and uploaded", str(r))
        check(changed_ids(base["pinecone"], s["pinecone"]) == {target}, "only that vector changed in Pinecone",
              str(changed_ids(base["pinecone"], s["pinecone"])))
        check(changed_ids(base["sql_chunks"], s["sql_chunks"]) == {target} and r["sql_changed"] == 1, "only that SQL chunk changed")
        with engine.connect() as c:
            body = c.execute(text("SELECT CHUNK_TEXT FROM SOPS.CHUNKS WHERE CHUNK_ID = :i"), {"i": target}).scalar_one()
        check("$800" in body and "$750" not in body, "SQL holds the new text")
        check(set(s["pinecone"]) == set(base["pinecone"]) and consistent(s), "same 32 IDs, stores consistent")

        print("\nTest 3: remove a document (roles-and-contacts.xlsx and its metadata file)")
        (TMP / "roles-and-contacts.xlsx").unlink()
        (TMP / "roles-and-contacts.xlsx.meta.json").unlink()
        before = s
        r = run_pipeline(TMP)
        s = snapshot(index, engine)
        gone = {i for i in before["pinecone"] if i.startswith("roles-and-contacts@")}
        check(len(gone) == 8 and set(before["pinecone"]) - set(s["pinecone"]) == gone, "its 8 vectors left Pinecone")
        check(not any(i.startswith("roles-and-contacts@") for i in s["sql_chunks"]), "its chunk rows left SQL")
        check(("roles-and-contacts", "1.0") not in s["sql_docs"], "its document row left SQL")
        check(r["embedded"] == 0 and r["pc_deleted"] == 8 and r["sql_deleted"] == 8, "nothing embedded, 8 deleted", str(r))
        check(len(s["pinecone"]) == 24 and consistent(s), "24 vectors left, stores consistent")

        print("\nTest 4: mark a document superseded (appeal-checklist.txt)")
        edit(TMP / "appeal-checklist.txt", "status: active", "status: superseded")
        before = s
        r = run_pipeline(TMP)
        s = snapshot(index, engine)
        ids5 = {i for i in before["pinecone"] if i.startswith("appeal-checklist@")}
        check(len(ids5) == 5 and set(before["pinecone"]) - set(s["pinecone"]) == ids5, "its 5 vectors left Pinecone")
        check(ids5 <= set(s["sql_chunks"]) and ids5.isdisjoint(s["view"]), "SQL keeps the chunks for history but hides them from the agent view")
        check(s["sql_docs"][("appeal-checklist", "1.0")] == "superseded" and ids5.isdisjoint(s["stored"]),
              "document marked superseded, vector flags cleared")
        check(consistent(s) and len(s["pinecone"]) == 19, "19 vectors left, stores consistent")

        print("\nTest 5: add a new document")
        (TMP / "test-new-sop.md").write_text(
            '---\ndoc_id: test-new-sop\ntitle: Test New SOP\nversion: "1.0"\neffective_date: 2026-12-22\n'
            'owner: Test (fictional)\nstatus: active\nsynthetic: true\n---\n\n# Test New SOP\n\n'
            '## 1. Rule\nThis fictional rule exists only to test adding a document.\n', encoding="utf-8")
        before = s
        r = run_pipeline(TMP)
        s = snapshot(index, engine)
        added = set(s["pinecone"]) - set(before["pinecone"])
        check(added == {"test-new-sop@1.0#s1"} and r["embedded"] == 1 and r["pc_upserted"] == 1, "one new vector, one chunk embedded", str(r))
        check("test-new-sop@1.0#s1" in s["sql_chunks"] and consistent(s), "new chunk in SQL, stores consistent")

        print("\nTest 6: two active versions of the same document are refused")
        shutil.copy(TMP / "denial-triage-v1.md", TMP / "denial-triage-v1-copy.md")
        edit(TMP / "denial-triage-v1-copy.md", "status: superseded", "status: active")
        edit(TMP / "denial-triage-v1-copy.md", "superseded_by: denial-triage-v2\n", "")
        env = {**os.environ, "SOPS_DIR": str(TMP)}
        out = subprocess.run([sys.executable, "-W", "ignore", str(HERE / "sop_chunking.py")], cwd=ROOT, env=env,
                             capture_output=True, text=True, encoding="utf-8")
        check(out.returncode != 0 and "More than one active version" in (out.stdout + out.stderr),
              "chunking stops with a clear message")
        (TMP / "denial-triage-v1-copy.md").unlink()
    finally:
        print("\nRestore: pipeline on the real sops/")
        shutil.rmtree(TMP, ignore_errors=True)
        run_pipeline(real)
        final = snapshot(index, engine)
        check(final["pinecone"] == base["pinecone"], "Pinecone back to the baseline (same IDs and hashes)")
        check(final["sql_chunks"] == base["sql_chunks"] and final["sql_docs"] == base["sql_docs"], "SQL back to the baseline")
        check(final["view"] == base["view"] and consistent(final), "agent view back to 32 chunks, stores consistent")

    failed = [m for ok, m in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
