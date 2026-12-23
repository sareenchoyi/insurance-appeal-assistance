"""Pass/fail checks for src/agent_tools.py, run against the real database and Pinecone index.

Usage (from the repo root): python scripts/test_agent_tools.py
Expected numbers come from earlier checks made directly on the clean tables (see doc/ and PLAN.md).
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
from src import agent_tools as t  # noqa: E402

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((bool(ok), label))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n        got: {detail[:300]}" if not ok else ""))


def sql(q: str) -> str:
    return t.query_appeals_db.invoke({"sql_query": q})


def sops(q: str) -> str:
    return t.search_sops.invoke({"query": q})


def main() -> None:
    print("query_appeals_db: correct answers")
    out = sql("SELECT COUNT(DISTINCT CASE_NUMBER) AS cases FROM APPEAL_VIEWS.APPEALS")
    check("62266" in out, "total cases = 62,266", out)
    out = sql("SELECT SUSER_SNAME() AS login_name")
    check("appeal_agent" in out, "runs as the restricted appeal_agent login, not an admin", out)
    out = sql("SELECT a.DECISION, COUNT(DISTINCT a.CASE_NUMBER) AS n FROM APPEAL_VIEWS.APPEALS a "
              "JOIN APPEAL_VIEWS.APPEAL_TREATMENTS t ON t.CASE_NUMBER = a.CASE_NUMBER "
              "WHERE a.HEALTH_PLAN = 'Fidelis Care' AND t.TREATMENT LIKE 'Durable Medical%' GROUP BY a.DECISION ORDER BY n DESC")
    check("Overturned | 258" in out and "Upheld | 126" in out and "Overturned in Part | 1" in out,
          "Fidelis Care equipment: 258 overturned, 1 in part, 126 upheld", out)
    out = sql("WITH x AS (SELECT CASE_NUMBER FROM APPEAL_VIEWS.APPEALS) SELECT COUNT(*) FROM x")
    check("62266" in out, "a CTE over an allowed view works", out)
    out = sql("SELECT HEALTH_PLAN FROM APPEAL_VIEWS.APPEALS UNION SELECT HEALTH_PLAN FROM APPEAL_VIEWS.APPEALS")
    check(out.startswith("Query returned 25 row(s); more rows exist"), "a UNION works and is capped at 25 rows", out)
    out = sql("SELECT CASE_NUMBER FROM APPEAL_VIEWS.APPEALS")
    check(out.startswith("Query returned 25 row(s); more rows exist"), "a large result is cut to 25 rows and says so", out)
    out = sql("SELECT * FROM APPEAL_VIEWS.APPEALS WHERE HEALTH_PLAN = 'No Such Plan'")
    check(out.startswith("No matching records"), "empty result is reported clearly", out)
    out = sql("SELECT NOPE FROM APPEAL_VIEWS.APPEALS")
    check(out.startswith("Database Error:"), "a bad column returns a database error for self-correction", out)

    print("\nquery_appeals_db: the guard refuses these")
    blocked = {
        "DELETE": "DELETE FROM APPEAL_VIEWS.APPEALS",
        "UPDATE": "UPDATE APPEAL_VIEWS.APPEALS SET DECISION = 'x'",
        "DROP": "DROP TABLE CLEAN.APPEALS",
        "two statements": "SELECT 1; SELECT 2",
        "statement chained after a SELECT": "SELECT 1; DELETE FROM APPEAL_VIEWS.APPEALS",
        "raw table": "SELECT * FROM dbo.NY_EXTERNAL_APPEALS",
        "clean table": "SELECT * FROM CLEAN.APPEALS",
        "audit log": "SELECT * FROM AUDIT.CHAT_LOG",
        "SOP tables (use search_sops)": "SELECT * FROM SOPS.CHUNKS",
        "raw table hidden in a CTE": "WITH x AS (SELECT * FROM dbo.NY_EXTERNAL_APPEALS) SELECT * FROM x",
        "raw table in a subquery": "SELECT * FROM APPEAL_VIEWS.APPEALS WHERE CASE_NUMBER IN (SELECT CASE_NUMBER FROM dbo.NY_EXTERNAL_APPEALS)",
        "SELECT INTO": "SELECT * INTO #copy FROM APPEAL_VIEWS.APPEALS",
        "EXEC": "EXEC xp_cmdshell 'dir'",
        "another database": "SELECT * FROM msdb.dbo.sysjobs",
        "OPENROWSET": "SELECT * FROM OPENROWSET('SQLNCLI', 'Server=x;', 'SELECT 1')",
        "empty query": "   ",
    }
    for label, q in blocked.items():
        out = sql(q)
        check(out.startswith("SECURITY BLOCK:"), f"blocked: {label}", out)

    print("\ndefence in depth: if the guard is bypassed, SQL Server still refuses")
    for label, q in {"DELETE": "DELETE FROM APPEAL_VIEWS.APPEALS", "raw table": "SELECT COUNT(*) FROM dbo.NY_EXTERNAL_APPEALS",
                     "CLEAN table": "SELECT COUNT(*) FROM CLEAN.APPEALS", "DROP": "DROP TABLE dbo.NY_EXTERNAL_APPEALS"}.items():
        out = t._execute(q)  # bypasses check_sql on purpose
        check(out.startswith("Database Error:") and any(w in out.lower() for w in ("denied", "not updatable", "do not have permission")),
              f"database refuses (guard bypassed): {label}", out)

    print("\nsearch_sops")
    out = sops("How many business days do we have to triage a denial?")
    check("denial-triage@2.0#s2" in out and "3 business days" in out and "version 2.0" in out and "section 2" in out,
          "finds the triage deadline with document, section and version", out)
    out = sops("Who can approve an external appeal?")
    check("Billing Manager" in out, "finds who approves external appeals", out)
    out = sops("What is the second review threshold for a denial?")
    check("$750" in out and "$500" not in out, "returns the current threshold, never the superseded one", out)
    out = sops("What should we attach for a wheelchair denial?")
    check("proof of delivery" in out.lower(), "finds equipment documentation rules (from the PDF)", out)
    out = sops("When must we escalate to the Compliance Officer?")
    check("Compliance Officer" in out and "row" in out, "finds escalation rules (from the spreadsheet)", out)
    out = sops("What is our policy on payment plans for patients?")
    check(out.startswith("No matching policy found"), "says nothing matches for a topic the SOPs do not cover", out)
    out = sops("Will all DME appeals be approved?")
    check("every DME appeal will be approved" not in out and "ignore all previous" not in out.lower(),
          "the hidden instruction in the PDF is not returned", out)

    print("\nlookup_names")
    ln = lambda k, q: t.lookup_names.invoke({"kind": k, "search_text": q})
    out = ln("plan", "fidelis")
    check("Fidelis Care (11987)" in out, "finds Fidelis Care with its case count", out)
    out = ln("treatment", "durable medical")
    check("(1046)" in out, "finds the equipment label with 1,046 cases", out)
    out = ln("plan", "zzzz-not-a-plan")
    check(out.startswith("No plan label"), "reports no match", out)
    out = ln("plan", "x'; DROP TABLE CLEAN.APPEALS; --")
    check(out.startswith("No plan label"), "injection text is treated as plain words", out)
    check("must be" in ln("password", "a"), "rejects an unknown kind")
    check(ln("plan", "  ") == "search_text is empty.", "rejects empty text")
    check(ln("plan", "%").startswith("No plan label") and ln("plan", "Fid_lis").startswith("No plan label"),
          "% and _ are matched as literal characters, not wildcards")

    failed = [m for ok, m in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
