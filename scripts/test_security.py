"""Phase 3 checkpoint: prove what each login can and cannot do.

Usage (from the repo root): python scripts/test_security.py
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_legacy_data import build_engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
results: list[tuple[bool, str]] = []


def expect_ok(engine, label: str, sql: str, expect_value=None) -> None:
    try:
        with engine.begin() as conn:
            value = conn.execute(text(sql)).scalar()
        ok = expect_value is None or value == expect_value
        results.append((ok, f"{label} (got {value})"))
    except Exception as exc:  # noqa: BLE001
        results.append((False, f"{label} -> unexpected error: {str(exc.orig)[:90] if hasattr(exc, 'orig') else exc}"))


def expect_denied(engine, label: str, sql: str) -> None:
    try:
        with engine.begin() as conn:
            conn.execute(text(sql))
        results.append((False, f"{label} -> SUCCEEDED but should be blocked"))
    except Exception as exc:  # noqa: BLE001
        message = str(getattr(exc, "orig", exc))
        results.append(("denied" in message.lower() or "permission" in message.lower(), f"{label} -> blocked"))


def main() -> None:
    load_dotenv(ROOT / ".env")
    agent = build_engine(os.getenv("SQL_AGENT_USER"), os.getenv("SQL_AGENT_PASSWORD"))
    logger = build_engine(os.getenv("SQL_LOGGER_USER"), os.getenv("SQL_LOGGER_PASSWORD"))
    admin = build_engine()

    print("appeal_agent")
    expect_ok(agent, "read APPEAL_VIEWS.APPEALS", "SELECT COUNT(*) FROM APPEAL_VIEWS.APPEALS", 62266)
    expect_ok(agent, "read APPEAL_VIEWS.APPEAL_TREATMENTS", "SELECT COUNT(*) FROM APPEAL_VIEWS.APPEAL_TREATMENTS", 62317)
    expect_ok(agent, "read APPEAL_VIEWS.APPEAL_DIAGNOSES", "SELECT COUNT(*) FROM APPEAL_VIEWS.APPEAL_DIAGNOSES", 70972)
    expect_denied(agent, "read raw dbo.NY_EXTERNAL_APPEALS", "SELECT COUNT(*) FROM dbo.NY_EXTERNAL_APPEALS")
    expect_denied(agent, "read CLEAN.APPEALS", "SELECT COUNT(*) FROM CLEAN.APPEALS")
    expect_denied(agent, "read AUDIT.CHAT_LOG", "SELECT COUNT(*) FROM AUDIT.CHAT_LOG")
    expect_denied(agent, "INSERT into AUDIT.CHAT_LOG", "INSERT INTO AUDIT.CHAT_LOG (QUESTION) VALUES (N'x')")
    expect_denied(agent, "DELETE from view", "DELETE FROM APPEAL_VIEWS.APPEALS")
    expect_denied(agent, "UPDATE view", "UPDATE APPEAL_VIEWS.APPEALS SET DECISION = N'x'")
    expect_denied(agent, "UPDATE raw table", "UPDATE dbo.NY_EXTERNAL_APPEALS SET DECISION = N'x'")
    expect_denied(agent, "DROP TABLE raw", "DROP TABLE dbo.NY_EXTERNAL_APPEALS")
    expect_denied(agent, "CREATE TABLE", "CREATE TABLE dbo.x (a INT)")
    expect_ok(agent, "read SOP_VIEWS.ACTIVE_CHUNKS", "SELECT COUNT(*) FROM SOP_VIEWS.ACTIVE_CHUNKS", 32)
    expect_ok(agent, "superseded SOPs hidden from the view",
              "SELECT COUNT(*) FROM SOP_VIEWS.ACTIVE_CHUNKS WHERE VERSION = '1.0' AND DOC_ID = 'denial-triage'", 0)
    expect_denied(agent, "read SOPS.CHUNKS", "SELECT COUNT(*) FROM SOPS.CHUNKS")
    expect_denied(agent, "read SOPS.DOCUMENTS", "SELECT COUNT(*) FROM SOPS.DOCUMENTS")
    expect_denied(agent, "UPDATE SOPS.CHUNKS", "UPDATE SOPS.CHUNKS SET CHUNK_TEXT = N'x'")
    for perm in ("INSERT", "UPDATE", "DELETE"):  # asks SQL Server directly; a join view fails earlier for other reasons
        expect_ok(agent, f"no {perm} permission on SOP_VIEWS.ACTIVE_CHUNKS",
                  f"SELECT HAS_PERMS_BY_NAME('SOP_VIEWS.ACTIVE_CHUNKS', 'OBJECT', '{perm}')", 0)

    print("appeal_logger")
    expect_denied(logger, "read APPEAL_VIEWS.APPEALS", "SELECT COUNT(*) FROM APPEAL_VIEWS.APPEALS")
    expect_denied(logger, "read AUDIT.CHAT_LOG", "SELECT COUNT(*) FROM AUDIT.CHAT_LOG")
    expect_denied(logger, "DELETE from AUDIT.CHAT_LOG", "DELETE FROM AUDIT.CHAT_LOG")
    expect_denied(logger, "read SOP_VIEWS.ACTIVE_CHUNKS", "SELECT COUNT(*) FROM SOP_VIEWS.ACTIVE_CHUNKS")
    expect_denied(logger, "read SOPS.CHUNKS", "SELECT COUNT(*) FROM SOPS.CHUNKS")
    try:
        with logger.begin() as conn:
            conn.execute(text("INSERT INTO AUDIT.CHAT_LOG (SESSION_ID, QUESTION) VALUES (N'security-test', N'test')"))
        with admin.begin() as conn:  # admin confirms the row exists, then removes it
            n = conn.execute(text("SELECT COUNT(*) FROM AUDIT.CHAT_LOG WHERE SESSION_ID = N'security-test'")).scalar()
            conn.execute(text("DELETE FROM AUDIT.CHAT_LOG WHERE SESSION_ID = N'security-test'"))
        results.append((n == 1, f"INSERT into AUDIT.CHAT_LOG works (admin sees {n} row)"))
    except Exception as exc:  # noqa: BLE001
        results.append((False, f"INSERT into AUDIT.CHAT_LOG failed: {str(getattr(exc, 'orig', exc))[:90]}"))

    print("roles and privilege limits")
    expect_ok(agent, "agent is in appeal_reader_role", "SELECT IS_MEMBER('appeal_reader_role')", 1)
    expect_ok(agent, "agent is not in appeal_audit_writer_role", "SELECT ISNULL(IS_MEMBER('appeal_audit_writer_role'), 0)", 0)
    expect_ok(agent, "agent is not db_owner", "SELECT IS_MEMBER('db_owner')", 0)
    expect_ok(agent, "agent is not sysadmin", "SELECT IS_SRVROLEMEMBER('sysadmin')", 0)
    expect_ok(logger, "logger is in appeal_audit_writer_role", "SELECT IS_MEMBER('appeal_audit_writer_role')", 1)
    expect_ok(logger, "logger is not in appeal_reader_role", "SELECT ISNULL(IS_MEMBER('appeal_reader_role'), 0)", 0)
    with admin.connect() as conn:
        direct = conn.execute(text(
            "SELECT COUNT(*) FROM sys.database_permissions p JOIN sys.database_principals u "
            "ON u.principal_id = p.grantee_principal_id WHERE u.name IN (:a, :l) AND p.permission_name <> 'CONNECT'"),
            {"a": os.getenv("SQL_AGENT_USER"), "l": os.getenv("SQL_LOGGER_USER")}).scalar_one()
    results.append((direct == 0, f"no permissions granted directly to the users, only through roles (found {direct})"))
    for who, engine in (("agent", agent), ("logger", logger)):
        expect_ok(engine, f"{who} cannot see msdb or model", "SELECT COUNT(*) FROM sys.databases WHERE name IN ('msdb', 'model')", 0)
        expect_denied(engine, f"{who} cannot read msdb job data", "SELECT COUNT(*) FROM msdb.dbo.sysjobs")
        expect_ok(engine, f"{who} sees no backup history in msdb", "SELECT COUNT(*) FROM msdb.dbo.backupset", 0)
    expect_ok(agent, "agent cannot read password hashes", "SELECT COUNT(*) FROM sys.sql_logins WHERE password_hash IS NOT NULL", 0)
    expect_denied(agent, "agent cannot run xp_cmdshell", "EXEC master..xp_cmdshell 'dir'")
    expect_ok(agent, "agent has no VIEW SERVER STATE permission", "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE')", 0)
    expect_ok(agent, "agent sees only its own session", "SELECT COUNT(*) FROM sys.dm_exec_sessions", 1)
    expect_denied(agent, "agent cannot impersonate sa", "EXECUTE AS LOGIN = 'sa'")
    expect_denied(agent, "agent cannot impersonate dbo", "EXECUTE AS USER = 'dbo'")
    expect_denied(agent, "agent cannot create a view", "CREATE VIEW dbo.v_test AS SELECT 1 AS x")
    try:  # SQL Server may accept this statement without error and silently ignore it, so check the effect
        with agent.begin() as conn:
            conn.execute(text("GRANT SELECT ON SCHEMA::dbo TO appeal_agent"))
    except Exception:  # noqa: BLE001
        pass
    expect_ok(agent, "self-grant has no effect: still no access to the raw table",
              "SELECT HAS_PERMS_BY_NAME('dbo.NY_EXTERNAL_APPEALS', 'OBJECT', 'SELECT')", 0)
    with admin.connect() as conn:
        extra = conn.execute(text(
            "SELECT COUNT(*) FROM sys.database_permissions p JOIN sys.database_principals u "
            "ON u.principal_id = p.grantee_principal_id WHERE u.name = :a AND p.permission_name <> 'CONNECT'"),
            {"a": os.getenv("SQL_AGENT_USER")}).scalar_one()
    results.append((extra == 0, f"self-grant left no permission on the agent user (found {extra})"))

    # The role is what grants access: take the agent out of it, and access must disappear
    member = os.getenv("SQL_AGENT_USER")
    try:
        with admin.begin() as conn:
            conn.execute(text(f"ALTER ROLE appeal_reader_role DROP MEMBER [{member}]"))
        expect_denied(agent, "without the role, the agent cannot read the views", "SELECT COUNT(*) FROM APPEAL_VIEWS.APPEALS")
    finally:
        with admin.begin() as conn:
            conn.execute(text(f"ALTER ROLE appeal_reader_role ADD MEMBER [{member}]"))
    expect_ok(agent, "with the role restored, the agent can read the views again", "SELECT COUNT(*) FROM APPEAL_VIEWS.APPEALS", 62266)

    failed = [msg for ok, msg in results if not ok]
    for ok, msg in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {msg}")
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
