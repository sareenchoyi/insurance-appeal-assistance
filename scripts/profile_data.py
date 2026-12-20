"""Phase 1: profile the DFS export. Read-only.

Usage (from the repo root): python scripts/profile_data.py
"""
import re
from pathlib import Path

import pandas as pd

FILE = Path(__file__).resolve().parents[1] / "data" / "raw" / "peasadata.xlsx"
CANDIDATES = ["Pain Management", "Durable Medical Equipment", "Physical Therapy"]
MIN_CASES = 30


def split_list(cell: str) -> list[str]:
    """Split "[A, B]" on commas, ignoring commas inside parentheses."""
    return [p.strip() for p in re.split(r",(?![^()]*\))", cell.strip("[]")) if p.strip()]


def main() -> None:
    raw = pd.read_excel(FILE, dtype=str)
    df = raw.drop_duplicates()
    print(f"Shape: {raw.shape}. Exact duplicate rows removed: {len(raw) - len(df):,}. Used: {len(df):,}")
    print(f"Columns: {list(raw.columns)}")
    print(f"Has Summary column: {'Summary' in raw.columns}")
    print("\nMissing share per column:\n", raw.isna().mean().to_string())
    print("\nDecision:\n", df["Decision"].value_counts().to_string())
    print("\nDecision Year:\n", df["Decision Year"].value_counts().sort_index().to_string())
    multi = df["Diagnosis"].map(lambda c: len(split_list(c)) > 1).mean()
    print(f"\nRows with more than one diagnosis category: {multi:.1%}")

    for name in CANDIDATES:
        sub = df[df["Treatment"].str.contains(name, regex=False)]
        table = pd.crosstab(sub["Health Plan"], sub["Decision"], margins=True, margins_name="Total")
        table = table.drop(index="Total").sort_values("Total", ascending=False)
        big = table[table["Total"] >= MIN_CASES]
        overturned = sub["Decision"].str.startswith("Overturned").mean()
        print(f"\n=== {name}: {len(sub):,} cases, {overturned:.0%} overturned fully or in part ===")
        print(f"Plans: {len(table)} total, {len(big)} with at least {MIN_CASES} cases, "
              f"covering {big['Total'].sum():,} cases")
        print(big.to_string())
        print("By year:", sub["Decision Year"].value_counts().sort_index().to_dict())
        print("By denial reason:", sub["Denial Reason"].value_counts().to_dict())


if __name__ == "__main__":
    main()
