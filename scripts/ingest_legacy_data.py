"""Load the DFS external appeals export into dbo.NY_EXTERNAL_APPEALS, all columns as text.

Usage (from the repo root):
    python scripts/ingest_legacy_data.py --dry-run   # read and check the file only
    python scripts/ingest_legacy_data.py             # load; fails if the table exists
    python scripts/ingest_legacy_data.py --replace   # drop and reload the table
"""
import argparse
import os
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.types import NVARCHAR

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FILE = ROOT / "data" / "raw" / "peasadata.xlsx"
SCHEMA = "dbo"
TABLE = "NY_EXTERNAL_APPEALS"

# File header -> (database column, NVARCHAR length)
COLUMNS = {
    "Case Number": ("CASE_NUMBER", 30),
    "Diagnosis": ("DIAGNOSIS", 1000),
    "Treatment": ("TREATMENT", 500),
    "Health Plan": ("HEALTH_PLAN", 300),
    "Coverage Type": ("COVERAGE_TYPE", 100),
    "Decision": ("DECISION", 50),
    "Denial Reason": ("DENIAL_REASON", 100),
    "Gender": ("GENDER", 50),
    "Age Range": ("AGE_RANGE", 20),
    "Decision Year": ("DECISION_YEAR", 10),
    "Agent": ("APPEAL_AGENT", 100),
}


def read_export(path: Path) -> pd.DataFrame:
    """Read every sheet, check the headers, and rename to database column names."""
    sheets = pd.read_excel(path, sheet_name=None, dtype=str)
    for name, frame in sheets.items():
        if set(frame.columns) != set(COLUMNS):
            missing = sorted(set(COLUMNS) - set(frame.columns))
            extra = sorted(set(frame.columns) - set(COLUMNS))
            sys.exit(f"Sheet '{name}' columns differ. Missing: {missing}. Unexpected: {extra}.")
        print(f"Sheet '{name}': {len(frame):,} rows")
    df = pd.concat(sheets.values(), ignore_index=True)
    return df.rename(columns={src: dst for src, (dst, _) in COLUMNS.items()})


def build_engine(user=None, password=None):
    password = password or os.getenv("SQL_ADMIN_PASSWORD")
    if not password or password == "change-me":
        sys.exit("Set SQL_ADMIN_PASSWORD in .env.")
    url = URL.create(
        "mssql+pyodbc",
        username=user or os.getenv("SQL_ADMIN_USER", "sa"),
        password=password,
        host=os.getenv("SQL_SERVER_HOST", "127.0.0.1"),
        port=int(os.getenv("SQL_SERVER_PORT", "1433")),
        database=os.getenv("SQL_DATABASE", "appeals"),
        query={
            "driver": os.getenv("SQL_ODBC_DRIVER", "ODBC Driver 18 for SQL Server"),
            # The local container uses a self-signed certificate.
            "TrustServerCertificate": "yes",
        },
    )
    return create_engine(url, fast_executemany=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--replace", action="store_true", help="drop and reload the table")
    parser.add_argument("--dry-run", action="store_true", help="do not connect to the database")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    df = read_export(args.file)

    for dst, length in COLUMNS.values():
        longest = df[dst].str.len().max()
        if longest > length:
            sys.exit(f"{dst}: longest value is {longest} characters, column allows {length}.")

    print(f"File total: {len(df):,} rows, {df['CASE_NUMBER'].nunique():,} unique case numbers")
    if args.dry_run:
        print("Dry run: nothing written.")
        return

    engine = build_engine()
    df.to_sql(
        TABLE,
        engine,
        schema=SCHEMA,
        index=False,
        if_exists="replace" if args.replace else "fail",
        chunksize=5000,
        dtype={dst: NVARCHAR(length) for dst, length in COLUMNS.values()},
    )

    with engine.connect() as conn:
        loaded = conn.execute(text(f"SELECT COUNT(*) FROM {SCHEMA}.{TABLE}")).scalar_one()
    print(f"Table {SCHEMA}.{TABLE}: {loaded:,} rows")
    if loaded != len(df):
        sys.exit("Row count mismatch between file and table.")
    print("Row counts match.")


if __name__ == "__main__":
    main()
