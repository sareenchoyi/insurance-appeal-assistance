# Health Appeal Lens

An AI assistant for clinic billing staff. Ask a plain-language question and it answers from two sources, kept separate:

- **What past cases show:** outcomes of past New York *external* insurance appeals, by health plan, treatment, coverage type and year, with case numbers as evidence.
- **What our policy says:** the clinic's own procedures (SOPs), found by semantic search over documents in five file formats.

> Not legal or medical advice. The clinic SOPs in this repo are fictional examples ("Example Clinic").

**Status:** the assistant works end to end on a local machine (database, agent, chat UI, audit log, 25-question evaluation). Cloud deployment and user interviews are not done yet. See [PLAN.md](PLAN.md).

<!-- Add a screenshot here: docs/screenshot.png -->

## The problem

Clinic staff must decide whether a denied service is worth appealing. New York publishes thousands of past external appeal decisions, but nobody can read them all. Staff also have to follow the clinic's own approval rules, which live in documents.

**Assumption, not yet validated:** that billing staff find this decision hard. It will be tested in interviews (PLAN.md, Phase 8) before it is treated as fact.

## What the data does and does not cover

- Only appeals that reached **external review** in **New York**, decision years 2019 to 2026.
- It records the **outcome** (Upheld, Overturned, Overturned in Part) and a denial reason category. It does **not** record why a case was decided, so the assistant never explains reasoning.
- There is no count of denied claims that were never appealed, so it cannot give a success rate. The assistant says "past cases show" and never predicts an individual appeal.
- Under 30 cases, it says there are too few to see a pattern.

Source: New York State Department of Financial Services, External Appeals database (https://www.dfs.ny.gov/public-appeal/search). Published for information only; the raw export is not redistributed here.

Numbers: 63,516 raw rows, 1,250 exact duplicates removed, **62,266 cases**. First treatment category analysed: Durable Medical Equipment, 1,046 cases.

## How it works

```
 Question ──► Streamlit chat (app.py) ──► LangGraph agent (src/orchestrator.py)
                                              │  Claude decides which tool to call, reads the result, repeats
                  ┌───────────────────────────┼───────────────────────────┐
                  ▼                           ▼                           ▼
            lookup_names               query_appeals_db               search_sops
        wording → exact labels      one read-only SELECT          local bge-m3 embedding
                  │                           │                    → Pinecone → text from SQL
                  └──────────────┬────────────┘                           │
                                 ▼                                        ▼
                SQL Server 2022 (Docker): login appeal_agent can read ONLY the curated views
                  APPEAL_VIEWS.*  (from CLEAN.*, from raw dbo table)      SOP_VIEWS.ACTIVE_CHUNKS

   Every question ──► AUDIT.CHAT_LOG, written by a different login that can only INSERT
```

- **Agent:** an explicit LangGraph graph (reasoner and tools nodes, memory per conversation). Model: `claude-sonnet-5-5`. The system prompt is in [src/prompts/system.md](src/prompts/system.md).
- **Tools:** [src/agent_tools.py](src/agent_tools.py).
- **Cleaning:** exact duplicates removed; health-plan spellings merged by a reviewed map ([mappings/](mappings/)); plans that look alike but are different companies are deliberately **not** merged; multi-value treatment and diagnosis fields split into their own tables.
- **Policy search:** six fictional SOPs in markdown, txt, csv, xlsx and pdf, each with its own chunker. Local embeddings (`BAAI/bge-m3`, no paid embedding API). Pinecone holds vectors only; the text lives in SQL. Only the active version of a document is indexed, so an old rule such as the superseded $500 threshold is never returned. Changes are applied incrementally by text hash. See [doc/SOP_PIPELINE.md](doc/SOP_PIPELINE.md).

## Security: enforced by the database, not the prompt

The model is never trusted to behave. Even a fully hijacked agent cannot change data:

- The agent's login belongs to a role with `SELECT` on the curated views only, with explicit `DENY` on everything else, including the raw table and DDL.
- The audit logger is a separate login that can only `INSERT` into one table and cannot read anything back.
- On top of that, a parser (sqlglot) rejects anything but a single `SELECT` over the allowed views, caps results at 25 rows, and sets a query timeout. This gives the model a clear message early. It is not the protection.
- Text returned by tools (including policy passages) is treated as data. A hidden instruction planted in one SOP PDF is stripped at ingestion and tested to never come back.

Details and the 50 automated checks: [doc/SECURITY.md](doc/SECURITY.md).

## Results (measured, 2026-12-22)

| Check | Result |
|---|---|
| Security tests (`scripts/test_security.py`) | 50 / 50 |
| Agent tool tests (`scripts/test_agent_tools.py`) | 42 / 42 |
| SOP change tests: edit, remove, supersede, add (`scripts/test_sop_changes.py`) | 24 / 24 |
| SOP retrieval, 12 questions: expected passage ranked first / in top 5 | 10 / 12 and 12 / 12 |
| Agent evaluation, 25 questions (`scripts/run_eval.py`) | 25 / 25 on the last two full runs |

How the 25-question evaluation works: expected numbers are computed by SQL at grading time, never typed by hand or taken from the model; rules also check required and forbidden wording, tool use, and that every case number in an answer exists in the data. It covers counts, small samples, name resolution, unanswerable questions, policy, policy plus data, and safety.

The path to 25/25 was not clean (22, 24, 24, then 25, 25). The failures found a made-up case number, a missed policy rule, and three flaws in my own grading rules. Full history: [evals/README.md](evals/README.md).

**Limits:** 25 questions is a small set; the agent is not deterministic (one question passed and failed on different runs); wording checks can miss a good answer phrased differently; results are for one model (`claude-sonnet-5-5`) and have not been compared with others.

## Run it yourself

Needs Python 3.11, Docker, ODBC Driver 18 for SQL Server, an Anthropic API key and a Pinecone key.

```bash
cp .env.example .env            # fill in your own values; never commit .env
pip install -r requirements.txt
bash scripts/setup_db.sh        # SQL Server 2022 in Docker (port bound to 127.0.0.1 only)
# put the DFS export at data/raw/peasadata.xlsx (not included)
python scripts/ingest_legacy_data.py   # raw table
python scripts/clean_data.py           # CLEAN.* tables
python scripts/setup_security.py       # roles, logins, curated views, audit table
python scripts/run_sop_pipeline.py     # chunk, embed, upload to Pinecone, load SQL
streamlit run app.py
```

Tests: `python scripts/test_security.py`, `scripts/test_agent_tools.py`, `scripts/test_sop_changes.py`. The evaluation (`scripts/run_eval.py`) calls the model and costs API credit.

Database notes: data lives in the named volume `mssql-data` (`docker compose down -v` deletes it). Port 1433 is bound to `127.0.0.1`; on a server, use an SSH tunnel and never open 1433 to the internet.

## Repository map

| Path | What |
|---|---|
| `app.py`, `src/` | chat UI, agent graph, tools, audit logger, prompt |
| `scripts/` | ingestion, cleaning, security setup, SOP pipeline, tests, evaluation runner |
| `sops/` | fictional clinic policy documents (5 formats) |
| `mappings/` | reviewed health-plan and treatment merge maps |
| `evals/` | SOP retrieval questions, 25-question agent evaluation, saved results |
| `doc/` | design (HLD, LLD), security, SOP pipeline, pitch |
| `PLAN.md` | phases and checkpoints |

## What is different from the tutorial

The overall shape (SQL Server, read-only views, LangGraph agent, Streamlit with audit log) follows Krish Naik's cold-chain logistics tutorial (https://github.com/nimowhyca/cold-chain-logistics-FDE-Project). This repo is a rewrite in a different domain, with these changes:

- Real public data with a documented cleaning pipeline and merge decisions, instead of generated data.
- Database roles and curated views as the security boundary, a separate insert-only audit login, and a test suite that proves it. Not just a guard in the tool code.
- A SQL parser guard instead of keyword matching.
- A name-lookup tool, so "Fidelis" resolves to the exact data label.
- A multi-format SOP pipeline with versioning, incremental updates, hidden-instruction stripping, and local embeddings.
- Answers must carry sample sizes and case numbers, and refuse prediction.
- A measured evaluation with expected numbers computed in SQL.

## Not done yet

User interviews to test the core assumption; model and cost comparison; deployment to a cloud server (SSH tunnel, closed database port, disabled `sa`, billing alert); a screenshot above.

## Data ownership

The data remains the property of its publisher (NYS DFS).
