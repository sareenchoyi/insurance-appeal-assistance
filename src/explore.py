"""Data behind the "Explore the data" page. No model calls, so it costs nothing to use.

Reads only the curated views, through the same restricted login the agent uses.
"""
import pandas as pd
from sqlalchemy import text

from src.agent_tools import _engine

DECISIONS = ["Overturned", "Overturned in Part", "Upheld"]


def _df(sql: str, **params) -> pd.DataFrame:
    with _engine().connect() as conn:
        return pd.read_sql(text(sql), conn, params=params)


def headline() -> dict:
    row = _df("SELECT COUNT(DISTINCT CASE_NUMBER) AS cases, COUNT(DISTINCT HEALTH_PLAN) AS plans, "
              "MIN(DECISION_YEAR) AS first_year, MAX(DECISION_YEAR) AS last_year FROM APPEAL_VIEWS.APPEALS").iloc[0]
    return {k: int(v) for k, v in row.items()}


def treatments() -> pd.DataFrame:
    return _df("SELECT TREATMENT AS treatment, COUNT(DISTINCT CASE_NUMBER) AS cases "
               "FROM APPEAL_VIEWS.APPEAL_TREATMENTS GROUP BY TREATMENT ORDER BY cases DESC")


def years() -> list[int]:
    return [int(y) for y in _df("SELECT DISTINCT DECISION_YEAR AS y FROM APPEAL_VIEWS.APPEALS ORDER BY y")["y"]]


def outcomes_by_plan(treatment: str, first_year: int, last_year: int) -> pd.DataFrame:
    """One row per plan: cases per decision, total, and the share overturned fully or in part."""
    long = _df(
        "SELECT a.HEALTH_PLAN AS health_plan, a.DECISION AS decision, COUNT(DISTINCT a.CASE_NUMBER) AS n "
        "FROM APPEAL_VIEWS.APPEALS a JOIN APPEAL_VIEWS.APPEAL_TREATMENTS t ON t.CASE_NUMBER = a.CASE_NUMBER "
        "WHERE t.TREATMENT = :t AND a.DECISION_YEAR BETWEEN :y1 AND :y2 GROUP BY a.HEALTH_PLAN, a.DECISION",
        t=treatment, y1=first_year, y2=last_year)
    if long.empty:
        return pd.DataFrame(columns=["health_plan", *DECISIONS, "total", "pct_overturned"])
    wide = long.pivot_table(index="health_plan", columns="decision", values="n", aggfunc="sum", fill_value=0)
    for d in DECISIONS:
        if d not in wide:
            wide[d] = 0
    wide = wide[DECISIONS]
    wide["total"] = wide.sum(axis=1)
    wide["pct_overturned"] = ((wide["Overturned"] + wide["Overturned in Part"]) / wide["total"] * 100).round(0)
    return wide.sort_values("total", ascending=False).reset_index()


def example_cases(treatment: str, plan: str, first_year: int, last_year: int) -> pd.DataFrame:
    return _df(
        "SELECT TOP 25 a.CASE_NUMBER AS case_number, a.DECISION AS decision, a.DECISION_YEAR AS year, "
        "a.COVERAGE_TYPE AS coverage, a.DENIAL_REASON AS denial_reason "
        "FROM APPEAL_VIEWS.APPEALS a JOIN APPEAL_VIEWS.APPEAL_TREATMENTS t ON t.CASE_NUMBER = a.CASE_NUMBER "
        "WHERE t.TREATMENT = :t AND a.HEALTH_PLAN = :p AND a.DECISION_YEAR BETWEEN :y1 AND :y2 "
        "ORDER BY a.DECISION_YEAR DESC, a.CASE_NUMBER DESC",
        t=treatment, p=plan, y1=first_year, y2=last_year)
