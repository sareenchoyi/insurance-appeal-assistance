#!/usr/bin/env bash
# Start SQL Server 2022 in Docker, wait until healthy, create the database.
# Works in Git Bash, WSL and Ubuntu (EC2). Run from the repo root.
set -euo pipefail

if [ ! -f .env ]; then
  echo "No .env found. Run: cp .env.example .env  and set SQL_ADMIN_PASSWORD." >&2
  exit 1
fi

set -a; . ./.env; set +a
: "${SQL_ADMIN_PASSWORD:?Set SQL_ADMIN_PASSWORD in .env}"
DB="${SQL_DATABASE:-appeals}"

if [ "$SQL_ADMIN_PASSWORD" = "change-me" ]; then
  echo "Replace the placeholder SQL_ADMIN_PASSWORD in .env first." >&2
  exit 1
fi

docker compose up -d

echo -n "Waiting for SQL Server to become healthy"
for _ in $(seq 1 60); do
  status=$(docker inspect -f '{{.State.Health.Status}}' appeals-sqlserver 2>/dev/null || echo starting)
  [ "$status" = "healthy" ] && break
  echo -n "."; sleep 5
done
echo
if [ "$status" != "healthy" ]; then
  echo "SQL Server did not become healthy. Check: docker compose logs sqlserver" >&2
  exit 1
fi

# Password is read inside the container from its own environment, not passed on the command line.
docker exec appeals-sqlserver bash -c \
  "/opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P \"\$MSSQL_SA_PASSWORD\" -b \
   -Q \"IF DB_ID(N'$DB') IS NULL CREATE DATABASE [$DB]; SELECT name FROM sys.databases WHERE name = N'$DB';\""

echo "Ready: localhost:${SQL_SERVER_PORT:-1433}, database '$DB'."
