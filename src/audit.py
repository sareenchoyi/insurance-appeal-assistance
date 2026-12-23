"""Audit log: one row per question in AUDIT.CHAT_LOG.

Uses the separate appeal_logger login, which can INSERT into that one table and nothing else. It cannot
read the log back and cannot see the appeal data. A logging failure never blocks an answer.
"""
import os
from functools import lru_cache

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from src.agent_tools import ROOT

load_dotenv(ROOT / ".env")


@lru_cache(maxsize=1)
def _engine():
    user, password = os.getenv("SQL_LOGGER_USER"), os.getenv("SQL_LOGGER_PASSWORD")
    if not user or not password or password == "change-me":
        raise RuntimeError("Set SQL_LOGGER_USER and SQL_LOGGER_PASSWORD in .env.")
    url = URL.create(
        "mssql+pyodbc", username=user, password=password,
        host=os.getenv("SQL_SERVER_HOST", "127.0.0.1"), port=int(os.getenv("SQL_SERVER_PORT", "1433")),
        database=os.getenv("SQL_DATABASE", "appeals"),
        query={"driver": os.getenv("SQL_ODBC_DRIVER", "ODBC Driver 18 for SQL Server"),
               "TrustServerCertificate": "yes"})
    return create_engine(url, pool_pre_ping=True)


def log_turn(session_id: str, question: str, answer: str, tool_calls: list[dict], error: str | None = None) -> str | None:
    """Write one audit row. Returns an error message if logging failed, else None."""
    sql_text = "\n---\n".join(c["args"].get("sql_query", "") for c in tool_calls if c["tool"] == "query_appeals_db") or None
    try:
        with _engine().begin() as conn:
            conn.execute(
                text("INSERT INTO AUDIT.CHAT_LOG (SESSION_ID, QUESTION, SQL_TEXT, ROW_COUNT, ANSWER, ERROR) "
                     "VALUES (:s, :q, :sql, :n, :a, :e)"),
                {"s": session_id, "q": question, "sql": sql_text, "n": None,  # rows returned are not tracked; the SQL text is
                 "a": answer, "e": error if error else None})
        return None
    except Exception as exc:
        return f"audit log failed: {' '.join(str(getattr(exc, 'orig', exc)).split())[:200]}"
