# Recordings

Recordings for the search-recall evals. They are data, so they live in the private
bucket and not in git (`docs/data-storage.md`). Git keeps this file, `queries.yaml`,
`baseline.json` and `MANIFEST.json`, which holds the hash of every recording. Run
`uv run python -m pipeline data pull` to download them. Format: `specs/005-crawler-search-recall/contracts/recordings.md`.

## Allowed content

URLs, titles, anchor text, status codes, sizes, page counts, hashes, the recorded
verdict fields and timestamps.

Never: snippets, page text, question text, file bytes or request headers.
URLs are redacted by `redact_url()` before any writer records them.
`tests/crawler/test_no_question_text.py` scans this tree.

## Files you edit by hand

Only `labels.yaml` and `expected.yaml`, and only through `crawler eval` commands.
Everything else is written by `crawler eval dump`.
After either one, run `uv run python -m pipeline data push --only recordings` before you
commit the new `MANIFEST.json`.
