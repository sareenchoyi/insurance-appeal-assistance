"""Phase 3: create views, audit table and the two limited logins. Safe to rerun.

Usage (from the repo root): python scripts/setup_security.py
Runs as the admin login. Passwords come from .env.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_legacy_data import build_engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def lit(value: str) -> str:
    """Quote a value as a T-SQL string literal."""
    return "N'" + value.replace("'", "''") + "'"


def ident(value: str) -> str:
    if not value.replace("_", "").isalnum():
        sys.exit(f"Unsafe name in .env: {value!r}")
    return f"[{value}]"


def main() -> None:
    load_dotenv(ROOT / ".env")
    db = os.getenv("SQL_DATABASE", "appeals")
    agent, agent_pw = os.getenv("SQL_AGENT_USER"), os.getenv("SQL_AGENT_PASSWORD")
    logger, logger_pw = os.getenv("SQL_LOGGER_USER"), os.getenv("SQL_LOGGER_PASSWORD")
    for name, value in [("agent", agent_pw), ("logger", logger_pw)]:
        if not value or value == "change-me":
            sys.exit(f"Set the {name} password in .env.")
    if not agent or not logger:
        sys.exit("Set SQL_AGENT_USER and SQL_LOGGER_USER in .env.")

    statements = [
        # Schemas
        "IF SCHEMA_ID('APPEAL_VIEWS') IS NULL EXEC('CREATE SCHEMA APPEAL_VIEWS')",
        "IF SCHEMA_ID('AUDIT') IS NULL EXEC('CREATE SCHEMA AUDIT')",
        # Views over the clean tables: the only thing the agent may read
        "CREATE OR ALTER VIEW APPEAL_VIEWS.APPEALS AS SELECT CASE_NUMBER, HEALTH_PLAN, COVERAGE_TYPE, "
        "DECISION, DENIAL_REASON, GENDER, AGE_RANGE, DECISION_YEAR, APPEAL_AGENT FROM CLEAN.APPEALS",
        "CREATE OR ALTER VIEW APPEAL_VIEWS.APPEAL_TREATMENTS AS SELECT CASE_NUMBER, TREATMENT FROM CLEAN.APPEAL_TREATMENTS",
        "CREATE OR ALTER VIEW APPEAL_VIEWS.APPEAL_DIAGNOSES AS SELECT CASE_NUMBER, DIAGNOSIS FROM CLEAN.APPEAL_DIAGNOSES",
        # Audit log
        "IF OBJECT_ID('AUDIT.CHAT_LOG') IS NULL CREATE TABLE AUDIT.CHAT_LOG ("
        "ID BIGINT IDENTITY PRIMARY KEY, LOGGED_AT DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(), "
        "SESSION_ID NVARCHAR(100) NULL, QUESTION NVARCHAR(MAX) NULL, SQL_TEXT NVARCHAR(MAX) NULL, "
        "ROW_COUNT INT NULL, ANSWER NVARCHAR(MAX) NULL, ERROR NVARCHAR(MAX) NULL)",
        # Server logins (CREATE LOGIN cannot take parameters, so values are quoted above)
        f"IF SUSER_ID({lit(agent)}) IS NULL CREATE LOGIN {ident(agent)} WITH PASSWORD = {lit(agent_pw)}, "
        f"CHECK_POLICY = ON, DEFAULT_DATABASE = {ident(db)} ELSE ALTER LOGIN {ident(agent)} WITH PASSWORD = {lit(agent_pw)}",
        f"IF SUSER_ID({lit(logger)}) IS NULL CREATE LOGIN {ident(logger)} WITH PASSWORD = {lit(logger_pw)}, "
        f"CHECK_POLICY = ON, DEFAULT_DATABASE = {ident(db)} ELSE ALTER LOGIN {ident(logger)} WITH PASSWORD = {lit(logger_pw)}",
        # Database users
        f"IF USER_ID({lit(agent)}) IS NULL CREATE USER {ident(agent)} FOR LOGIN {ident(agent)}",
        f"IF USER_ID({lit(logger)}) IS NULL CREATE USER {ident(logger)} FOR LOGIN {ident(logger)}",
        # Agent: read the views, nothing else. The explicit DENYs make the intent visible.
        f"GRANT SELECT ON SCHEMA::APPEAL_VIEWS TO {ident(agent)}",
        f"DENY SELECT, INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::dbo TO {ident(agent)}",
        f"DENY SELECT, INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::CLEAN TO {ident(agent)}",
        f"DENY SELECT, INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::AUDIT TO {ident(agent)}",
        f"DENY INSERT, UPDATE, DELETE ON SCHEMA::APPEAL_VIEWS TO {ident(agent)}",
        # Logger: insert into the audit log only
        f"GRANT INSERT ON AUDIT.CHAT_LOG TO {ident(logger)}",
        f"DENY SELECT, UPDATE, DELETE ON SCHEMA::AUDIT TO {ident(logger)}",
        f"DENY SELECT, INSERT, UPDATE, DELETE ON SCHEMA::dbo TO {ident(logger)}",
        f"DENY SELECT, INSERT, UPDATE, DELETE ON SCHEMA::CLEAN TO {ident(logger)}",
        f"DENY SELECT, INSERT, UPDATE, DELETE ON SCHEMA::APPEAL_VIEWS TO {ident(logger)}",
    ]
    engine = build_engine()
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
    print(f"Created views, AUDIT.CHAT_LOG and logins '{agent}' and '{logger}' in database '{db}'.")


if __name__ == "__main__":
    main()
