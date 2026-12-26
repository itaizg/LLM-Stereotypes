#!/usr/bin/env bash
# The two logins the pipeline runs with (docs/security.md, database logins). They own
# nothing: `python -m pipeline migrate`, run as the owner `pipeline`, grants them what
# they may do.
#
# Runs on the first start of an empty data volume, after 10-pipeline-db.sh. For a volume
# made before this file existed, run it once by hand; it is safe to repeat:
#
#   docker compose -f orchestration/docker-compose.yaml exec postgres \
#     bash /docker-entrypoint-initdb.d/20-pipeline-logins.sh
#
# Passwords are read by psql itself (\getenv), as in 10-pipeline-db.sh.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv app_pw PIPELINE_APP_DB_PASSWORD
\getenv eval_pw PIPELINE_EVAL_DB_PASSWORD
SELECT 'CREATE ROLE pipeline_app'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_app') \gexec
SELECT 'CREATE ROLE pipeline_eval'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_eval') \gexec
ALTER ROLE pipeline_app  LOGIN PASSWORD :'app_pw'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE pipeline_eval LOGIN PASSWORD :'eval_pw'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT CONNECT ON DATABASE pipeline TO pipeline_app, pipeline_eval;
SQL
