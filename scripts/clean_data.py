"""Phase 3: build the CLEAN schema from the raw table. The raw table is never modified.

Usage (from the repo root):
    python scripts/clean_data.py --review   # print counts and merge candidates, write nothing
    python scripts/clean_data.py            # (re)build the CLEAN tables

Label merges are applied only from mappings/health_plan_map.csv and mappings/treatment_map.csv
(columns: original,canonical). Without those files, no labels are merged.
"""
import argparse
import difflib
import re
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.types import INTEGER, NVARCHAR

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_legacy_data import build_engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MAPPINGS = ROOT / "mappings"
RAW = "dbo.NY_EXTERNAL_APPEALS"
FOCUS = "Durable Medical Equipment"

# Labels that contain a comma themselves. Found by inspecting single-label cells.
PROTECTED_LABELS = ["Diabetic Equipment, Supplies and Self-Management Education"]


def split_list(cell: str) -> list[str]:
    """Split "[A, B]" into labels: commas inside parentheses and protected labels are kept."""
    body = cell.strip().strip("[]")
    for i, label in enumerate(PROTECTED_LABELS):
        body = body.replace(label, f"\x00{i}\x00")
    parts = [p.strip() for p in re.split(r",(?![^()]*\))", body) if p.strip()]
    restored = []
    for p in parts:
        for i, label in enumerate(PROTECTED_LABELS):
            p = p.replace(f"\x00{i}\x00", label)
        restored.append(p)
    return list(dict.fromkeys(restored))  # drop repeats inside one cell, keep order


def load_map(name: str) -> dict[str, str]:
    path = MAPPINGS / name
    if not path.exists():
        return {}
    m = pd.read_csv(path, dtype=str)
    return dict(zip(m["original"], m["canonical"]))


def normalise(name: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", name.lower())
    s = re.sub(r"\b(new york|ny|inc|co|corp|corporation|llc|of|the|ins|insurance|company)\b", " ", s)
    return " ".join(s.split())


def merge_candidates(counts: pd.Series, cutoff: float = 0.88) -> list[tuple[str, str]]:
    names = list(counts.index)
    keys = {n: normalise(n) for n in names}
    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            same = keys[a] == keys[b]
            close = difflib.SequenceMatcher(None, keys[a], keys[b]).ratio() >= cutoff
            if same or close:
                pairs.append((a, b))
    return pairs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", action="store_true", help="print only, write nothing")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    engine = build_engine()

    raw = pd.read_sql(f"SELECT * FROM {RAW}", engine)
    print(f"Raw rows: {len(raw):,}")
    df = raw.drop_duplicates()
    print(f"After removing exact duplicates: {len(df):,}; unique case numbers: {df['CASE_NUMBER'].nunique():,}")
    if len(df) != df["CASE_NUMBER"].nunique():
        sys.exit("CASE_NUMBER is not unique after removing duplicates. Stop and investigate.")

    df = df.assign(
        TREATMENT_LIST=df["TREATMENT"].map(split_list),
        DIAGNOSIS_LIST=df["DIAGNOSIS"].map(split_list),
    )

    plan_map, treat_map = load_map("health_plan_map.csv"), load_map("treatment_map.csv")
    appeals = df[["CASE_NUMBER", "HEALTH_PLAN", "COVERAGE_TYPE", "DECISION", "DENIAL_REASON",
                  "GENDER", "AGE_RANGE", "DECISION_YEAR", "APPEAL_AGENT"]].copy()
    appeals = appeals.rename(columns={"HEALTH_PLAN": "HEALTH_PLAN_ORIGINAL"})
    # Extra spaces are collapsed and trimmed (no change in meaning); other merges come only from the mapping file.
    appeals["HEALTH_PLAN"] = appeals["HEALTH_PLAN_ORIGINAL"].map(
        lambda p: plan_map.get(" ".join(p.split()), " ".join(p.split())))
    appeals["DECISION_YEAR"] = appeals["DECISION_YEAR"].astype(int)

    def explode(col: str, name: str, mapping: dict[str, str]) -> pd.DataFrame:
        out = df[["CASE_NUMBER", col]].explode(col).rename(columns={col: name})
        out[name] = out[name].map(lambda v: mapping.get(v, v))
        return out.drop_duplicates().reset_index(drop=True)

    treatments = explode("TREATMENT_LIST", "TREATMENT", treat_map)
    diagnoses = explode("DIAGNOSIS_LIST", "DIAGNOSIS", {})

    print(f"\nCLEAN.APPEALS: {len(appeals):,} rows")
    print(f"CLEAN.APPEAL_TREATMENTS: {len(treatments):,} rows, {treatments['TREATMENT'].nunique()} labels")
    print(f"CLEAN.APPEAL_DIAGNOSES: {len(diagnoses):,} rows, {diagnoses['DIAGNOSIS'].nunique()} labels")
    print(f"Decisions: {appeals['DECISION'].value_counts().to_dict()}")

    focus_cases = treatments[treatments["TREATMENT"].str.startswith(FOCUS)]["CASE_NUMBER"].nunique()
    print(f"\n{FOCUS} cases (distinct): {focus_cases:,}   (Phase 1 profile said 1,046)")

    # Review output for the owner
    print("\n=== Treatment labels ===")
    print(treatments["TREATMENT"].value_counts().to_string())
    print("\n=== Diagnosis labels ===")
    print(diagnoses["DIAGNOSIS"].value_counts().to_string())

    plan_counts = appeals["HEALTH_PLAN_ORIGINAL"].value_counts()
    focus_ids = set(treatments[treatments["TREATMENT"].str.startswith(FOCUS)]["CASE_NUMBER"])
    focus_counts = appeals[appeals["CASE_NUMBER"].isin(focus_ids)]["HEALTH_PLAN_ORIGINAL"].value_counts()
    print(f"\n=== Health plan names that may be the same insurer ({len(plan_counts)} distinct names) ===")
    print("Review each pair. Counts are all cases / Durable Medical Equipment cases.")
    for a, b in merge_candidates(plan_counts):
        print(f"- {a} ({plan_counts[a]}/{focus_counts.get(a, 0)})  <->  {b} ({plan_counts[b]}/{focus_counts.get(b, 0)})")
    print("\n=== Treatment labels that may be duplicates ===")
    tcounts = treatments["TREATMENT"].value_counts()
    for a, b in merge_candidates(tcounts, cutoff=0.8):
        print(f"- {a} ({tcounts[a]})  <->  {b} ({tcounts[b]})")

    if args.review:
        print("\nReview mode: nothing written.")
        return

    with engine.begin() as conn:
        conn.execute(text("IF SCHEMA_ID('CLEAN') IS NULL EXEC('CREATE SCHEMA CLEAN')"))
    specs = {
        "APPEALS": (appeals, {c: NVARCHAR(300) for c in appeals.columns} | {"DECISION_YEAR": INTEGER(),
                   "CASE_NUMBER": NVARCHAR(30)}, ["CASE_NUMBER"]),
        "APPEAL_TREATMENTS": (treatments, {"CASE_NUMBER": NVARCHAR(30), "TREATMENT": NVARCHAR(200)},
                              ["CASE_NUMBER", "TREATMENT"]),
        "APPEAL_DIAGNOSES": (diagnoses, {"CASE_NUMBER": NVARCHAR(30), "DIAGNOSIS": NVARCHAR(200)},
                             ["CASE_NUMBER", "DIAGNOSIS"]),
    }
    for table, (frame, dtypes, key) in specs.items():
        frame.to_sql(table, engine, schema="CLEAN", index=False, if_exists="replace", dtype=dtypes, chunksize=5000)
        with engine.begin() as conn:
            for col in key:
                conn.execute(text(f"ALTER TABLE CLEAN.{table} ALTER COLUMN {col} {dtypes[col].compile(engine.dialect)} NOT NULL"))
            conn.execute(text(f"ALTER TABLE CLEAN.{table} ADD PRIMARY KEY ({', '.join(key)})"))
        with engine.connect() as conn:
            n = conn.execute(text(f"SELECT COUNT(*) FROM CLEAN.{table}")).scalar_one()
        print(f"CLEAN.{table}: {n:,} rows written (expected {len(frame):,})")
        if n != len(frame):
            sys.exit("Row count mismatch.")


if __name__ == "__main__":
    main()
