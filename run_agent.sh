## Prepare environment
uv sync --locked --extra dev --extra pipeline --extra crawler
## Prepare postgresql
brew install postgresql@17
brew services start postgresql@17
psql -lqt | cut -d '|' -f 1 | grep -qw llm_stereotypes || createdb llm_stereotypes

## Set .env
set -a; source .env; set +a;

## Run the agent
uv run --env-file .env python -m crawler run --config configs/average_run.yaml


## Rebuild the HTML report for the run that just finished (the newest run folder)
RUN_ID=$(basename "$(ls -td "${CRAWLER_RESULTS_DIR:-results/crawler}"/cr_* | head -1)")
uv run --env-file .env python -m crawler report "$RUN_ID"
open "${CRAWLER_RESULTS_DIR:-results/crawler}/$RUN_ID/report.html"
