# Low-level design: Health Appeal Lens

Status: proposed, except section 1. Read with [HLD.md](HLD.md).

## 1. Raw layer (built)
`dbo.NY_EXTERNAL_APPEALS`, all NVARCHAR: CASE_NUMBER, DIAGNOSIS, TREATMENT, HEALTH_PLAN, COVERAGE_TYPE, DECISION, DENIAL_REASON, GENDER, AGE_RANGE, DECISION_YEAR, APPEAL_AGENT.
Loaded by `scripts/ingest_legacy_data.py`. Never modified by later steps.

## 2. Clean layer (schema `CLEAN`)
| Table | Key | Columns |
|---|---|---|
| APPEALS | CASE_NUMBER | HEALTH_PLAN, HEALTH_PLAN_ORIGINAL, COVERAGE_TYPE, DECISION, DENIAL_REASON, GENDER, AGE_RANGE, DECISION_YEAR (INT), APPEAL_AGENT |
| APPEAL_TREATMENTS | CASE_NUMBER, TREATMENT | |
| APPEAL_DIAGNOSES | CASE_NUMBER, DIAGNOSIS | |

Rules:
1. Remove exact duplicate rows. Afterwards CASE_NUMBER is unique (62,266).
2. Strip the surrounding `[ ]`. Split on commas that are not inside parentheses. Check the resulting category list by hand, because a category name may itself contain a comma.
3. Merge plan and treatment labels only through a mapping file approved by the owner.
4. Print row counts after each step.

The script rebuilds the layer from raw, so it can be rerun.

## 3. Views and logins
Schema `APPEAL_VIEWS`: one view per clean table.

| Login | Allowed | Used by |
|---|---|---|
| sa | Everything | Setup, ingestion, cleaning only |
| appeal_agent | SELECT on schema APPEAL_VIEWS | The query tool |
| appeal_logger | INSERT on AUDIT.CHAT_LOG | The app's logging code |

A separate logger login keeps the agent login purely read-only. This changes PLAN.md, which gives the agent login INSERT.

Test: as appeal_agent, a view query succeeds; reading the raw table and any INSERT, UPDATE, DELETE or DROP fail.

## 4. Query tool
`query_appeals_db(sql)`

Checks before execution (parse the SQL rather than match keywords):
- exactly one statement, and it is a SELECT
- no `SELECT INTO`
- only objects in APPEAL_VIEWS

Limits at execution: at most 200 rows returned, 15-second timeout.
Errors go back to the model, with at most 2 retries.
Protection during execution: the appeal_agent permissions.

## 5. Agent
LangGraph loop: model -> tool -> model, until it answers. The system prompt is set inside the graph and contains the view schema and these rules:
- Count cases with `COUNT(DISTINCT CASE_NUMBER)`, because the child views repeat cases.
- State the number of cases behind every percentage.
- Below 30 cases, say there are too few to compare.
- Cite example case numbers returned by a query. Never write one from memory.
- Say "past cases show". Refuse outcome predictions and denial rates.
- State that the data covers only external appeals in New York.

Conversation history is kept per session so follow-up questions work.

## 6. Interface and audit log
Streamlit chat showing each SQL query and its result.
`AUDIT.CHAT_LOG`: id, timestamp, session id, question, SQL, row count, answer, error.
The UI tells users not to enter patient information, since questions are logged and sent to the model provider.

## 7. Evaluation
25 questions with answers computed independently in SQL or pandas, including questions that must be refused. Record pass rate and failures.

## Open
- Language model and provider.
- Approved plan and treatment mappings.
- First category to test (proposed: Durable Medical Equipment).
