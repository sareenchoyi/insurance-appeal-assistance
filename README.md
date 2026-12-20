# Health Appeal Lens (working name)

> Work in progress. Not legal or medical advice.

## Problem

Clinic billing staff must decide whether a denied service is worth appealing. A wrong call can cost staff time or lost payment, and can delay patient care. New York publishes thousands of past external appeal decisions, but there are too many to read.

This project is an AI assistant that answers plain-language questions and compares past external appeal outcomes by health plan and treatment, with links to the underlying cases.

**Assumption, not yet validated:** that billing staff find this decision hard. This will be tested through interviews (see PLAN.md, Phase 8) before it is treated as fact.

## What the data does and does not cover

- Only appeals that reached **external review** in **New York**.
- There is no denominator (denied claims that were never appealed are absent), so this project does not compute or claim a denial rate.
- The assistant describes what past cases show. It does not predict whether an appeal will succeed.

## Data source

New York State Department of Financial Services (DFS), External Appeals database:
https://www.dfs.ny.gov/public-appeal/search

The data is published for informational purposes only. The raw export is not redistributed in this repository.

## Credits

Architecture adapted from Krish Naik's cold chain logistics FDE tutorial
(https://github.com/nimowhyca/cold-chain-logistics-FDE-Project): SQL Server, read-only semantic view, LangGraph agent with SQL and vector-search tools, Streamlit UI with audit log. This repo is a rewrite for a different domain.

## Status

See [PLAN.md](PLAN.md) for phases and checkpoints.

## Setup

Copy `.env.example` to `.env` and fill in your own values. Never commit `.env`.

### Local database (SQL Server 2022 in Docker)

Requires Docker with Compose. From the repo root:

```bash
cp .env.example .env        # then set SQL_ADMIN_PASSWORD to a strong password of your own
bash scripts/setup_db.sh    # starts the container, waits until healthy, creates the database
```

- Data lives in the named volume `mssql-data`, so it survives `docker compose stop/start` and container re-creation. `docker compose down -v` deletes it.
- Port 1433 is bound to `127.0.0.1` only. On EC2, connect through an SSH tunnel; never open 1433 to the internet.
- Check health: `docker inspect -f '{{.State.Health.Status}}' appeals-sqlserver`
- Logs: `docker compose logs sqlserver`
- Manual query: `docker exec -it appeals-sqlserver bash -c '/opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P "$MSSQL_SA_PASSWORD"'`
- Stop: `docker compose stop`
