## Prepare environment
uv sync --locked --extra dev --extra pipeline --extra crawler
## Prepare postgresql
brew install postgresql@17
brew services start postgresql@17
psql -lqt | cut -d '|' -f 1 | grep -qw llm_stereotypes || createdb llm_stereotypes

## Run the agent
uv run --env-file .env python -m crawler run --config configs/average_run.yaml


## Rebuild the HTML report for the run that just finished (the newest run folder).
## .env is only ever read by uv, as data: sourcing it would run any command in it.
RESULTS_DIR=$(uv run --env-file .env printenv CRAWLER_RESULTS_DIR || true)
RESULTS_DIR=${RESULTS_DIR:-results/crawler}
RUN_ID=$(basename "$(ls -td "$RESULTS_DIR"/cr_* | head -1)")
uv run --env-file .env python -m crawler report "$RUN_ID"
open "$RESULTS_DIR/$RUN_ID/report.html"
