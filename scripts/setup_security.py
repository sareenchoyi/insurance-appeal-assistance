"""Create the curated views, the audit table, two database roles and two limited logins. Safe to rerun.

Usage (from the repo root): python scripts/setup_security.py
Runs as the admin login. Passwords come from .env.

Access model (enforced by SQL Server, not by prompts):
  appeal_reader_role        SELECT on the views in APPEAL_VIEWS and SOP_VIEWS, nothing else
  appeal_audit_writer_role  INSERT on AUDIT.CHAT_LOG, nothing else
Logins hold no permissions of their own; they only belong to a role.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_legacy_data import build_engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
READER, WRITER = "appeal_reader_role", "appeal_audit_writer_role"
ALL_SCHEMAS = ["dbo", "CLEAN", "AUDIT", "SOPS", "APPEAL_VIEWS", "SOP_VIEWS"]
ALL_RIGHTS = "SELECT, INSERT, UPDATE, DELETE, EXECUTE"
DDL_RIGHTS = "CREATE TABLE, CREATE VIEW, CREATE PROCEDURE, CREATE FUNCTION, CREATE SCHEMA, ALTER ANY SCHEMA"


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
    a, l = ident(agent), ident(logger)

    statements = [
        # Schemas
        *[f"IF SCHEMA_ID('{s}') IS NULL EXEC('CREATE SCHEMA {s}')" for s in ALL_SCHEMAS if s != "dbo"],
        # Curated views over the clean tables: the only thing the agent may read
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
        f"IF SUSER_ID({lit(agent)}) IS NULL CREATE LOGIN {a} WITH PASSWORD = {lit(agent_pw)}, "
        f"CHECK_POLICY = ON, DEFAULT_DATABASE = {ident(db)} ELSE ALTER LOGIN {a} WITH PASSWORD = {lit(agent_pw)}",
        f"IF SUSER_ID({lit(logger)}) IS NULL CREATE LOGIN {l} WITH PASSWORD = {lit(logger_pw)}, "
        f"CHECK_POLICY = ON, DEFAULT_DATABASE = {ident(db)} ELSE ALTER LOGIN {l} WITH PASSWORD = {lit(logger_pw)}",
        # No anonymous access to this database
        "IF DB_NAME() NOT IN ('master', 'tempdb', 'msdb', 'model') REVOKE CONNECT FROM guest",
        # Database users
        f"IF USER_ID({lit(agent)}) IS NULL CREATE USER {a} FOR LOGIN {a}",
        f"IF USER_ID({lit(logger)}) IS NULL CREATE USER {l} FOR LOGIN {l}",
        # Roles
        f"IF DATABASE_PRINCIPAL_ID('{READER}') IS NULL CREATE ROLE {READER} AUTHORIZATION dbo",
        f"IF DATABASE_PRINCIPAL_ID('{WRITER}') IS NULL CREATE ROLE {WRITER} AUTHORIZATION dbo",
        # Remove any permissions granted directly to the users, so roles are the only source of access
        *[f"REVOKE {ALL_RIGHTS} ON SCHEMA::{s} FROM {u}" for u in (a, l) for s in ALL_SCHEMAS],
        f"REVOKE INSERT ON AUDIT.CHAT_LOG FROM {l}",
        # Reader role: read the curated views, nothing else
        f"GRANT SELECT ON SCHEMA::APPEAL_VIEWS TO {READER}",
        f"GRANT SELECT ON SCHEMA::SOP_VIEWS TO {READER}",
        *[f"DENY {ALL_RIGHTS} ON SCHEMA::{s} TO {READER}" for s in ("dbo", "CLEAN", "AUDIT", "SOPS")],
        *[f"DENY INSERT, UPDATE, DELETE, EXECUTE ON SCHEMA::{s} TO {READER}" for s in ("APPEAL_VIEWS", "SOP_VIEWS")],
        f"DENY {DDL_RIGHTS} TO {READER}",
        # Audit writer role: add log rows, nothing else
        f"GRANT INSERT ON AUDIT.CHAT_LOG TO {WRITER}",
        f"DENY SELECT, UPDATE, DELETE, EXECUTE ON SCHEMA::AUDIT TO {WRITER}",
        *[f"DENY {ALL_RIGHTS} ON SCHEMA::{s} TO {WRITER}" for s in ("dbo", "CLEAN", "SOPS", "APPEAL_VIEWS", "SOP_VIEWS")],
        f"DENY {DDL_RIGHTS} TO {WRITER}",
        # Membership
        f"IF IS_ROLEMEMBER('{READER}', {lit(agent)}) <> 1 ALTER ROLE {READER} ADD MEMBER {a}",
        f"IF IS_ROLEMEMBER('{WRITER}', {lit(logger)}) <> 1 ALTER ROLE {WRITER} ADD MEMBER {l}",
    ]
    engine = build_engine()
    with engine.begin() as conn:  # one transaction: all of it applies, or none of it
        for stmt in statements:
            conn.execute(text(stmt))
    with engine.begin() as conn:  # server-level permissions can only be set from master
        conn.execute(text("USE master"))
        for login in (a, l):  # hide the other databases on the server from both logins
            conn.execute(text(f"DENY VIEW ANY DATABASE TO {login}"))
    print(f"Applied {len(statements) + 2} statements in database '{db}': roles {READER} and {WRITER}; "
          f"members '{agent}' and '{logger}'.")


if __name__ == "__main__":
    main()
