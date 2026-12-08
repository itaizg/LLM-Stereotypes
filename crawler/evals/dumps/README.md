# Recordings

Committed recordings for the search-recall evals. Format: `specs/005-crawler-search-recall/contracts/recordings.md`.

## Allowed content

URLs, titles, anchor text, status codes, sizes, page counts, hashes, the recorded
verdict fields and timestamps.

Never: snippets, page text, question text, file bytes or request headers.
URLs are redacted by `redact_url()` before any writer records them.
`tests/crawler/test_no_question_text.py` scans this tree.

## Files you edit by hand

Only `labels.yaml` and `expected.yaml`, and only through `crawler eval` commands.
Everything else is written by `crawler eval dump`.
