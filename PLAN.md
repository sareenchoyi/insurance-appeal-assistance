# PLAN: health appeal assistant

Each phase ends with a checkpoint. Do not start the next phase until the checkpoint passes and the owner says go.

## Phase 0: Repo hygiene (30 min)
- .gitignore: .env, data/raw/, data/cache/, venv/, __pycache__/
- .env.example with placeholder names only (SQL_SERVER_HOST, SQL_ADMIN_USER, SQL_ADMIN_PASSWORD,
  SQL_AGENT_USER, SQL_AGENT_PASSWORD, PINECONE_API_KEY, model settings)
- README skeleton: problem statement, data source credit (NY DFS), tutorial credit, "not legal or medical advice"
- Decide: keep repo public or private while building
Checkpoint: `git status` shows no secrets or data files tracked.

## Phase 1: Profile the data (decision gate)
Script: scripts/profile_data.py. Print shape, columns, missing share per column, Decision counts,
Decision Year counts, blank/short Summary share, multi-diagnosis share, and
Treatment x Health Plan x Decision for candidate categories.
Questions to answer:
1. Do summaries contain the reviewer's reasoning, and for what share of rows and which years?
2. Which treatment category to start with? Candidates: Pain Management, Durable Medical Equipment,
   Physical Therapy. Choose by case count per plan and summary quality.
3. How many plans have at least ~30 cases in the chosen category?
Checkpoint: owner picks the category. If summaries are mostly empty, change the plan: the assistant
becomes an outcome-statistics tool, not an "explain why" tool.

## Phase 2: SQL Server and ingestion
- SQL Server 2022 in Docker, volume for persistence, password from .env, port bound to localhost.
- scripts/ingest_appeals.py: combine yearly sheets if needed, load all rows to dbo.NY_EXTERNAL_APPEALS as text.
Checkpoint: table row count equals the file row count; physical therapy count by decision printed.

## Phase 3: Clean layer and security
- Split Diagnosis into a child table (case_number, diagnosis). Merge duplicate Treatment labels.
  Add typed Decision Year. Keep the original columns untouched.
- Create schema APPEAL_VIEWS and a view over the cleaned data.
- Create a read-only login for the agent: SELECT on the view only, DENY on dbo. Test that the raw table is blocked.
Checkpoint: agent login can SELECT the view and fails on the raw table.

## Phase 4: Summary search (Pinecone)
- Embed Summary text for the chosen category first (a few hundred to a few thousand rows), then expand.
- Metadata per chunk: case_number, health_plan, treatment, decision, year.
- Embedding model: local BAAI/bge-m3 or an API model; keep the index name tied to the model.
Checkpoint: a sample question returns relevant cases with correct metadata.

## Phase 5: Agent
- Tools: query_appeals_db (SELECT only, row limit, parameter checks) and search_appeal_summaries.
  Drop the weather tool; it has no use here.
- LangGraph loop like the tutorial. Load the system prompt in the graph itself, not only in the terminal runner,
  so the Streamlit app uses it too.
- System prompt: cite case numbers, say "past cases show", refuse outcome predictions, state coverage limits,
  say "I couldn't find enough cases" when n is small and report n with every rate.
- SQL safety: allow a single SELECT statement only, reject semicolons and non-SELECT keywords,
  and rely on database permissions as the real protection.
Checkpoint: five hand-picked questions answered correctly with citations.

## Phase 6: Evaluation (this is what makes it credible)
Write 25 questions with answers computed directly in SQL or pandas (not by the model). Include:
counts by plan, overturn share by treatment and year, "show three similar cases", and questions that
should be refused (predict my appeal, denial rate, other states).
Script prints pass/fail and the failures.
Checkpoint: pass rate and failures recorded in the README.

## Phase 7: Interface and audit log
- Streamlit chat with visible tool calls and case links.
- Audit table: agent login gets INSERT only; admin login reads. Note in README that the log is
  not tamper-proof against the agent's own credentials unless writes go through a separate service.
- Fix known tutorial issues: pip install in the deploy workflow, no hardcoded passwords.

## Phase 8: Customer validation (run alongside phases 2 to 5, not after)
- Talk to 15 to 20 clinic billing staff. Ask what happened the last time they got a denial, what they do now,
  how long it takes, whether they ever look at past decisions, what they'd pay for.
- Do not pitch. Write answers into docs/interviews.md (no patient data, no real names).
- Kill criteria: nobody has the problem, or an existing tool already covers it.

## Phase 9: Deploy (last)
- EC2 Ubuntu, SSH from your IP only, port 1433 closed to the internet (use an SSH tunnel), own passwords,
  AWS billing alert, stop the instance when idle.
- GitHub Actions deploy only after the app works locally.

## Open questions for the owner
- Which treatment category first? DECIDED 2026-12-21: Durable Medical Equipment (1,046 cases, 8 plan names with 30+ cases before merging variants). Phase 1 checkpoint passed. The file has no Summary column, so Phase 4 is on hold and the assistant is an outcome-statistics tool.
- LLM and embedding choices: cost versus local models?
- Public or private repo while building?
- Is a startup the goal, or a portfolio piece? That decides how much weight Phase 8 gets.
