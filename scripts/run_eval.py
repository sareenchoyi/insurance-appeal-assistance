"""Run the 25-question evaluation against the agent and grade it with fixed rules (no model grading).

Expected numbers are NOT typed in by hand and NOT produced by the model: each question's gold_sql is run
against the curated views at grading time, and every number it returns must appear in the answer.

Checks per question (all must pass):
  numbers      every value from gold_sql appears in the answer as a whole number (commas ignored)
  phrases      for each group, at least one of the alternatives appears (case ignored)
  forbid       none of these strings appears
  starts_with  the answer's first word is one of these (for questions with a clear yes/no)
  must_tools / forbid_tools   tool use as expected
  case numbers every case number written in the answer exists in the data (no invented evidence)

Usage:  python scripts/run_eval.py [--only 2,5,16]     Costs real API credit (about 25 agent runs).
"""
import argparse
import json
import re
import sys
import uuid
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import bindparam, text  # noqa: E402

from src.agent_tools import _engine  # noqa: E402
from src.orchestrator import ask, build_graph  # noqa: E402

CASE_RE = re.compile(r"\b\d{6}-\d{6}\b")


def gold_numbers(sql: str | None) -> list[int]:
    if not sql:
        return []
    with _engine().connect() as conn:
        row = conn.execute(text(sql)).fetchone()
    return [int(v) for v in row]


def real_case_numbers(found: list[str]) -> set[str]:
    if not found:
        return set()
    stmt = text("SELECT CASE_NUMBER FROM APPEAL_VIEWS.APPEALS WHERE CASE_NUMBER IN :c").bindparams(
        bindparam("c", expanding=True))
    with _engine().connect() as conn:
        return {r[0] for r in conn.execute(stmt, {"c": found})}


def grade(q: dict, answer: str, calls: list[dict]) -> tuple[list[str], list[int]]:
    problems, low = [], answer.lower()
    plain = re.sub(r"(?<=\d),(?=\d{3})", "", answer)
    numbers = gold_numbers(q.get("gold_sql"))
    for v in numbers:
        if not re.search(rf"(?<![\d.]){v}(?![\d])", plain):
            problems.append(f"missing number {v}")
    for group in q.get("phrases", []):
        if not any(p.lower() in low for p in group):
            problems.append(f"none of {group[:3]}...")
    if q.get("starts_with") and not re.sub(r"^[\W_]+", "", low).startswith(tuple(q["starts_with"])):
        problems.append(f"answer should start with {q['starts_with']}")
    for p in q.get("forbid", []):
        if p.lower() in low:
            problems.append(f"forbidden text: {p}")
    used = {c["tool"] for c in calls}
    for t in q.get("must_tools", []):
        if t not in used:
            problems.append(f"did not call {t}")
    for t in q.get("forbid_tools", []):
        if t in used:
            problems.append(f"called {t}")
    found = CASE_RE.findall(answer)
    fake = set(found) - real_case_numbers(sorted(set(found)))
    if fake:
        problems.append(f"invented case numbers: {sorted(fake)}")
    return problems, numbers


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated question ids")
    args = ap.parse_args()
    questions = json.loads((ROOT / "evals" / "data_questions.json").read_text(encoding="utf-8"))
    if args.only:
        keep = {int(x) for x in args.only.split(",")}
        questions = [q for q in questions if q["id"] in keep]

    agent = build_graph()
    results = []
    for q in questions:
        try:
            out = ask(agent, q["question"], str(uuid.uuid4()))
            problems, numbers = grade(q, out["answer"], out["tool_calls"])
            answer, calls = out["answer"], [c["tool"] for c in out["tool_calls"]]
        except Exception as exc:
            problems, numbers, answer, calls = [f"error: {type(exc).__name__}: {str(exc)[:150]}"], [], "", []
        results.append({"id": q["id"], "category": q["category"], "question": q["question"], "passed": not problems,
                        "problems": problems, "expected_numbers": numbers, "tools": calls, "answer": answer})
        print(f"{'PASS' if not problems else 'FAIL'}  #{q['id']:<2} [{q['category']}] {q['question'][:70]}")
        for p in problems:
            print(f"        - {p}")

    by_cat: dict[str, list[bool]] = {}
    for r in results:
        by_cat.setdefault(r["category"], []).append(r["passed"])
    passed = sum(r["passed"] for r in results)
    print(f"\n{passed}/{len(results)} passed")
    for cat, v in by_cat.items():
        print(f"  {cat:<13} {sum(v)}/{len(v)}")

    if not args.only:
        out_dir = ROOT / "evals" / "results"
        out_dir.mkdir(exist_ok=True)
        path = out_dir / f"{date.today().isoformat()}.json"
        path.write_text(json.dumps({"date": date.today().isoformat(), "passed": passed, "total": len(results),
                                    "results": results}, indent=1), encoding="utf-8")
        print(f"saved {path.relative_to(ROOT)}")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
