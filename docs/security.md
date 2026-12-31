# Crawler security: threat model

The crawler reads the open web with an LLM agent, so everything it fetches is untrusted:
a page can try to steer the agent, attack a parser, point at an internal address, or
simply be something it should not touch. This page lists each hazard, the layer that
handles it, where it lives, the test that covers it and what a person sees.

Specs: [FR-008a, FR-008b, FR-031a](../specs/003-crawler-agent/spec.md) and
[research R16](../specs/003-crawler-agent/research.md). Everything in `crawler/guard.py`
is deterministic and offline.

**Status: all of this is tested offline only.** The guardrails have run against synthetic
fixtures and a replayed web, never against the live web (T035, the paid live run, is the
maintainer's). See "Not covered" before relying on any of it.

## Threats and controls

| Hazard | Control | Where | Test | What a person sees |
|---|---|---|---|---|
| Request to an internal or private address (SSRF), including through DNS and redirects | Every hop resolves, and every address must be public; the connection is pinned to the checked IP; at most 5 hops | `netsafe.py` | `tests/crawler/test_netsafe.py` | `non_public_address`, `bad_scheme`, `too_many_redirects` |
| A site that does not allow crawling | robots.txt is read first for every hop; logins, paywalls and CAPTCHAs are not bypassed | `probe.py` | `tests/crawler/test_probe.py` | `blocked`, `login_wall`, `paywall`, `captcha` |
| A page or search title steers the agent to a URL of its choosing (and data leaves in the query string) | A tool fetches only a URL the run has seen; overlong URLs and URLs with userinfo are refused before any request | `guard.py` (`SeenUrls`, `refuse_url`) | `tests/crawler/test_guard_layers.py` | tool error `url_not_from_results` or `bad_input`; no request in the log |
| Prompt injection in page text or a search title | Hidden characters and spoofed delimiters removed; instruction-like text (en, he, es, pt) flagged; a flagged page is never sent to the classifier; the classifier's output is schema-constrained | `guard.py`, `classify.py`, `sample.py`, `search.py` | `test_guard_layers.py` with `fixtures/injection/cases.yaml`; the injection page in `fixtures/replay/manifest.yaml` | `prompt_injection_suspected` (a failed proposal for page text; a flag for a title) |
| Approving a flagged source by accident | A group with `prompt_injection_suspected` or `unsafe_lexicon` needs `acknowledge_flags` to be approved; the review page shows the box only on those rows | `pipeline/decisions.py`, `review.py` | `tests/pipeline/test_decisions.py` (`TestFlaggedGroups`), `test_review.py` | import error naming the proposal |
| Adult, illegal or other unsafe sources | Safe search at the provider; a hand-curated domain blocklist before any request and on every hop; the classifier's safety label (confidence at least 0.6) rejects; the lexicon only flags, because pharmacology, health and history exams are legitimate | `guard.py` (`Safety`), `blocklist.yaml`, `safety.yaml`, `classify.py`, `search.py`, `probe.py` | `test_guard_layers.py`, `test_search.py`, replay fixtures | `unsafe_source`, `unsafe_content`, flag `unsafe_lexicon` |
| The worst category (sexual content involving minors) | One lexicon hit aborts the sample; nothing of the page is kept (no excerpt, title, hash or link); the URL is reduced to its host; a rejected record is written; the run escalates (exit 5) | `sample.py` (`_abort_severe`), `proposals.py` | `test_guard_layers.py` (`test_a_severe_page_keeps_nothing_and_stops_the_run`, synthetic marker terms only) | `unsafe_content`, a host-only row, run status `escalated` |
| An executable, archive or other file served as a page | Only HTML and PDF are read, decided by magic bytes first and `Content-Type` second | `guard.py` (`detect_type`) | `test_guard_layers.py` | `disallowed_type` |
| A PDF with active content | Raw bytes are scanned for JavaScript, Launch, embedded-file, rich-media and form-submission markers, with `#xx`-escaped names decoded. Compressed streams and metadata streams are skipped, because marker names turn up in them by chance; a metadata stream that holds an object header is still scanned. Compressed object streams, where a PDF may keep the same dictionaries, are decoded and scanned in the limited child process. Encryption alone is not a marker: a PDF that opens with the empty password is read, one that needs a password is refused | `guard.py` (`pdf_active_markers`), `pdf_worker.py` (`active_names`) | `test_guard_layers.py` | `active_pdf`, `password_required` |
| A PDF that crashes or exhausts the parser | The PDF is parsed in a child process with a 10 s timeout and CPU and memory limits; the child imports nothing of the crawler | `pdf_worker.py`, `guard.py` (`parse_pdf_isolated`) | `test_guard_layers.py` | `parse_aborted` |
| A compressed body that expands past the size cap | Caps count decoded bytes (`aiter_bytes`) | `netsafe.py` | `test_guard_layers.py` (`test_a_compressed_bomb_is_cut_at_the_decoded_size`) | a truncated sample |
| Man-in-the-middle on a fetch | Certificate verification is on for every client; a test fails if any `verify=False` appears | `pipeline/web.py` | `test_guard_layers.py` (`test_tls_verification_is_never_switched_off`) | not applicable |
| Credentials in a URL leaking to Langfuse or a report | Userinfo removed and credential-looking query values masked (`token`, `key`, `sig`, `x-amz-*`, `x-goog-*`, ...) in trace content and review text; stored URLs are intact at rest | `contracts.py` (`redact_url`), `tracing.py`, `review.py` | `test_contracts.py`, `test_tracing_export.py`, `test_review.py` | `***` in the value |
| Secrets in traces and logs | API keys and headers are redacted when an attribute is set, so every sink gets the redacted value | `tracing.py` | `tests/crawler/test_tracing.py` | `***` |
| Script or link injection in the review page | Every crawled string is escaped; a strict CSP blocks remote loads; a link is clickable only for a public http(s) URL without userinfo, and never for evidence or for a flagged proposal | `review.py` | `test_review.py` | the URL as text |
| SQL in crawled text, a file or a command-line value | Values travel separately from the query; only `pipeline/store.py` may use the database driver, and its methods do not accept a plain `str`, so a query with text pasted in fails the type check; ruff's S608 rule flags SQL built from strings; the login a run uses cannot drop a table (below) | `pipeline/store.py`, `pipeline/access.py` | `test_proposals.py` (`test_sql_in_crawled_text_is_stored_as_text`), `tests/pipeline/test_store.py`, `tests/test_store_boundary.py`, `tests/crawler/test_access.py` | the text, as text |
| A sitemap that attacks the XML parser (entity expansion, external files) or expands past memory | A document type is refused as the parser meets it, in any encoding; the decoded size is capped before parsing, gzip members included, and the files and URLs read per site are limited | `discover.py` (`_NoDoctype`, `_unzip`, `read_sitemaps`) | `test_discover.py` (`test_a_doctype_or_entity_is_refused`, `test_a_gzip_file_that_expands_past_the_limit_is_refused_before_parsing`) | a list marked incomplete: `unsafe_xml`, `size_limit` |
| A forged Common Crawl index that redirects queries elsewhere or floods the run | Queries go only to Common Crawl's own host, through the same address checks as any page; bytes, rows and requests are limited | `discover.py` (`latest_crawl`, `_cdx`) | `test_discover.py` (`test_the_index_address_must_be_common_crawls_own`, `test_the_run_limit_ends_a_domain_early_and_says_so`) | the method is skipped or marked incomplete |
| A hub page that fills memory (it is read whole, not cut) | A time limit on the whole read; 100 MB of decoded bytes and 6 million `<`, over either of which the page is refused. Hosts are read in parallel, so pages over 4 MB are read one at a time and every page is parsed one at a time, in a process limited to 8 GB (Linux only; macOS ignores that limit) | `evals/recall/dump.py` (`record_hub`, `HubTurns`), `evals/recall/hub_links.py` (`read_links`) | `test_recall_dump.py` (`test_a_compressed_hub_page_that_fills_memory_is_refused_whole`, `test_a_page_of_too_many_tags_is_refused_before_it_is_parsed`, `test_a_page_that_needs_too_much_memory_is_refused`, `test_large_pages_of_different_hosts_are_read_and_parsed_one_at_a_time`) | the hub is `unreachable`, with a warning in the log |
| A hub page that stalls the parser (unclosed links make the work grow with the square of the size) | At most 6 million `<`, counted in the decoded text, and a separate process per page, killed after 30 s plus 3 s per MB | `evals/recall/dump.py` (`record_hub`), `evals/recall/hub_links.py` (`read_links`) | `test_recall_dump.py` (`test_a_page_that_stalls_the_parser_is_stopped_and_refused`, `test_a_parser_process_that_dies_refuses_the_page`) | the hub is `unreachable`, with a warning in the log |
| Another site, or another program on this machine, writing labels through the local labelling page | It listens on 127.0.0.1 only and refuses any other `Host`; a write needs the token of that run and a JSON body | `evals/recall/label_web.py` | `test_recall_label_web.py` (`test_a_foreign_host_header_is_refused`, `test_a_write_without_the_token_is_refused_and_changes_nothing`, `test_a_form_post_is_refused`) | HTTP 403 or 415 |
| Markup in a crawled title or URL on the labelling page or in the run report | Crawled text is inserted as text (labelling page) or escaped (report); a strict CSP blocks any script but the page's own | `evals/recall/label.html`, `label_web.py`, `report.py` | `test_recall_label_web.py` (`test_the_page_carries_the_token_and_a_strict_csp`), `test_report.py` (`test_crawled_strings_are_text_and_unsafe_urls_never_links`, `test_the_csp_allows_only_the_pages_own_style`) | the text, as text |
| An edited expected-files list that runs code or damages the recordings | YAML is read with the safe loader, which builds no objects; every entry must match the schema; a tree that differs from its manifest is refused | `evals/recall/label.py`, `recordings.py` | `test_recall_hubs.py` (`test_an_invalid_edit_is_refused`), `test_recall_recordings.py` (`test_manifest_hash_mismatch_is_refused`) | exit 7, nothing saved |
| A crawled host or URL that becomes a file path outside the recordings | Names are built from checked host names and slugs; the final path must be inside the recordings folder | `evals/recall/recordings.py` (`safe_path`) | `test_recall_recordings.py` (`test_safe_path_refuses_escape`, `test_site_name_rejects_unsafe_domain`) | an error, nothing written |
| A page that steers the judge models | Page text is cleaned, marked as data and withheld when it reads like an instruction; a reply counts only as one of three labels for an item that was asked about | `evals/recall/judge/pages.py`, `judge/classify.py` | `test_judge_pages.py` (`test_text_flagged_as_instructions_is_withheld_whole`), `test_judge_classify.py` (`test_page_text_is_cleaned_again_and_marked_as_data`, `test_a_label_outside_the_three_values_is_no_verdict_with_its_cause`) | `flagged_injection`, or no verdict |
| A model's wrong or steered answer becoming a confirmed label (spec 007) | Both classifiers must give the same label, both with high confidence, on a page that was read; anything else waits for a person | Nothing is recorded without a benchmark that passed under today's label rules, nor while the stop rule is in force, and a confirmed label is never changed | `evals/recall/judge/combine.py`, `judge/record.py` | `test_judge_label.py` (`test_what_they_are_not_both_sure_of_stays_unconfirmed`, `test_a_failed_benchmark_records_nothing_and_names_the_check`, `test_the_stop_rule_records_nothing_until_a_new_benchmark`, `test_a_label_a_person_confirmed_during_the_run_is_kept`) | the item stays in the queue; exit 9 |
| A setting that decides which program runs | No command reads `$EDITOR`; no shell script sources a settings file or runs a variable, so `.env` is read as data | `evals/recall/label.py`, `run_agent.sh` | `test_recall_hubs.py` (`test_the_command_ignores_the_editor_settings_and_starts_no_program`), `tests/test_shell_scripts.py` | not applicable |
| A decision that leaves a mirror undecided | An import must list every current member of the group | `pipeline/decisions.py` | `tests/pipeline/test_decisions.py` | import error naming the missing proposal |
| A recordings manifest path that would write outside the recordings folder | Absolute paths and `..` are refused; then every path is resolved, links included, and must still be inside the folder. Both run before anything is downloaded | `pipeline/bucket.py` (`manifest_files`, `pull_recordings`) | `tests/pipeline/test_bucket.py` (`test_a_manifest_path_cannot_leave_the_tree`, `test_pull_does_not_follow_a_link_out_of_the_tree`) | `unsafe path in MANIFEST.json`, or `a link inside the recordings folder leads out of it` |
| A file in the data bucket, or on its way there, that was altered or damaged | The blob store refuses bytes that do not match the SHA-256 they are stored under, so such a file is never written to the checkout; the evals check every recording against `MANIFEST.json` again before using it | `pipeline/blobs.py`, `crawler/evals/recall/recordings.py` (`verify_manifest`) | `tests/pipeline/test_bucket.py` (`test_an_altered_file_in_the_bucket_is_not_downloaded`, `test_a_damaged_file_is_refused`), `tests/crawler/test_recall_recordings.py` (`test_manifest_hash_mismatch_is_refused`) | `FAILED BlobCorruptionError` in the log |

## Run console

The console (`orchestration/console/`, spec 008) runs pipeline commands from a page on
this machine. What it treats as untrusted: requests to its port, exam ids from the
catalog and ledger, and everything a stage prints.

| Hazard | First control | Second control | Tests (`tests/console/`) |
|---|---|---|---|
| Another site or program starting a run | Listens on 127.0.0.1 and refuses any other `Host` | A change needs the per-start token, in a header, with a JSON body of at most 64 KB | `test_console_server.py` (`test_a_foreign_host_name_is_refused`, `test_a_refused_request_changes_nothing`) |
| Another site asking for the exam list again and again, each time starting a process | Reads other than the page are refused when the browser says another site asked (`Sec-Fetch-Site`) | A lookup is stopped after 60 seconds | `test_console_server.py` (`test_another_site_cannot_start_lookups`) |
| The console framed by another page to steal a click | `frame-ancestors 'none'` on every answer | `X-Frame-Options: DENY` on every answer | `test_console_server.py` (`test_every_answer_forbids_framing`) |
| An exam id that becomes something else in a command | No shell: an argument list with this interpreter and `-m pipeline` | A start accepts only ids in the catalog, and an id must match `[a-z][a-z0-9_]*`, so none reads as an option | `test_console_engine.py` (`test_a_start_that_must_not_happen_issues_no_command`), `test_console_parity.py` |
| Markup in a stage's output running in the page | The page inserts text with `textContent` only | A content security policy that runs only the page's own script | `test_console_server.py` (`test_the_page_carries_the_token_under_a_nonce_policy`, `test_the_state_run_and_log_of_a_finished_run`) |
| A secret a stage prints ending up in a log or the history | Values of variables named like a key, token, secret, password or DSN are masked before anything is written | A password inside any connection address or `password=` setting is masked, known or not | `test_console_output.py`, `test_console_process.py` |
| SQL in a request or a stage's output | Values travel apart from the query | The connections that serve requests may only select, insert and update | `test_console_store.py` (`test_hostile_text_is_stored_and_read_back_unchanged`, `test_a_serving_connection_cannot_destroy_history`) |
| A label save that becomes something else in a command (spec 007) | One fixed argument list with this interpreter, no shell; what the page sent travels on standard input only | The console refuses anything but a known view, a 64-digit version and 1 to 100 answers with a known label; the crawler checks the whole save again before it writes | `test_console_judge.py` (`test_what_was_sent_reaches_the_command_only_as_input`, `test_a_bad_save_starts_nothing`), `tests/crawler/test_judge_review.py` (`test_something_that_is_not_a_save_exits_two_and_writes_nothing`) |
| Web text (a title, an address, a model's reason) running on the Judge review page | `textContent` only, and only an `http` or `https` address becomes a link | The same content security policy as the run page | `test_console_judge.py` (`test_the_review_page_holds_nothing_unsafe_or_blocked`, `test_both_pages_share_one_look_and_link_to_each_other`) |
| A model name that becomes something else in a judge command (spec 008) | No shell, and a name must match `[A-Za-z0-9][A-Za-z0-9._:/-]*`, so none reads as an option | A run starts only for models with a confirmed price in `prices.yaml`; the plan of any other has no cost and is never approved | `test_console_paid.py` (`test_a_model_name_that_could_read_as_an_option_starts_no_command`, `test_an_unknown_risen_or_changed_plan_is_never_approved`) |
| A run that spends more than was agreed (spec 008) | The console saves a run only with an approval of a plan it made itself, and makes the plan again just before the start | The judge command refuses any other plan and reserves the worst case of each request before it is sent, so it stops before the amount is passed | `test_console_paid.py` (`test_any_other_run_waits_for_a_person_and_is_approved_at_its_cost`, `test_an_approval_that_no_longer_holds_starts_nothing`), `tests/crawler/test_judge_budget.py`, `tests/crawler/test_judge_console.py` |
| Something other than a plan printed by the plan command | Every part the console uses is checked for its kind, and the rest is dropped | The page shows it with `textContent` only, under the same policy | `test_console_paid.py` (`test_something_that_is_not_a_plan_is_a_failure_of_the_command`) |
| A judge report or folder outside the judges' own being shown or uploaded (spec 008) | The folder name comes from the console's own history and must have the form the console makes | For the page, the resolved file must be inside the judges' folder and is sent as plain text under a policy that runs nothing; for the upload, `data push --run` refuses a folder outside the results and any link | `test_console_paid.py` (`test_a_report_or_folder_outside_the_judges_own_is_never_used`, `test_a_report_that_links_elsewhere_is_not_served`), `tests/pipeline/test_bucket.py` (`test_a_folder_that_is_not_one_run_is_refused`) |
| A configuration name that becomes something else in an agent command (spec 008) | No shell, and the name must match `[a-z0-9][a-z0-9_-]*`, so it holds no folder and never reads as an option | The name must be a regular file in `configs/`, not a link, both when the run is approved and just before it starts | `test_console_agent.py` (`test_only_a_configuration_from_the_folder_reaches_a_command`, `test_a_configuration_removed_after_the_approval_starts_nothing`) |
| An agent run that spends more than was agreed (spec 008) | The same approval of a plan the console made itself, made again just before the start | `crawler run` refuses any other plan, and reserves an estimate of the worst case of every attempt, retries and the fallback model included, before it is sent; an answer that still costs more is charged in full and nothing more is sent past the limit | `test_console_agent.py` (`test_an_approval_that_no_longer_holds_starts_nothing`), `tests/crawler/test_console_approval.py`, `tests/crawler/test_model_call.py` |
| A printed trace address that runs a script or hides a password (spec 008) | Only an `http` or `https` address with a host, no user name, no quotes and no spaces is saved | The page parses it again, makes a link only of `http` and `https`, and opens it without a referrer | `test_console_agent.py` (`test_an_address_that_is_not_a_plain_web_address_is_never_a_link`) |
| Web text in an agent's report running on the console's address (spec 008) | The report is written with escaped text and no script | It is served in a sandbox without scripts, forms, outside files or the console's own origin | `test_console_agent.py` (`test_the_report_keeps_its_look_and_can_run_nothing`), `tests/crawler/test_report.py` |
| Reading a file outside the console's logs | The path comes from the console's own history, never from a request | The resolved path must be inside its `logs/` folder | `test_console_server.py` (`test_a_log_path_outside_the_log_folder_is_never_read`) |

Not covered: any program running as you on this machine can read the page, its token and
the history folder. Another account on this machine cannot read the folder, but while the
console runs it can open the page, and so see the logs and start runs. Masking knows only the values it finds in the environment, plus
passwords inside addresses; a value shorter than four characters is left alone, because
replacing it would garble every log. Output is masked a whole line at a time, and a line
over 1 MB is left out.

## Database logins

Parameterized queries are the first layer against SQL injection. The logins are the layer
behind it: what an injected query could still do depends on who runs it.

| Login | Variable | Used by | May |
|---|---|---|---|
| `pipeline` (owner) | `PIPELINE_ADMIN_DSN` | `python -m pipeline migrate` only | everything in the pipeline database |
| `pipeline_app` | `PIPELINE_DSN` | the pipeline and the crawler | read and write rows; not create (even a temporary one), alter, truncate or drop a table |
| `pipeline_eval` | `PIPELINE_EVAL_DSN` | `crawler eval dump`, `crawler.evals.live` | use the scratch schema `crawler_eval`; read and write the shared request times (`host_requests`); nothing else |

`pipeline/grants.sql` is the whole list of rights, set again by every `migrate`. Only
`migrate` changes the schema: any other command that finds it missing or old stops and
says to run it. A command whose `PIPELINE_DSN` or `PIPELINE_EVAL_DSN` could still create or
drop tables in the real schema stops before it reads or writes anything.

An eval drops the tables of the one before it. If anything else is left in `crawler_eval`,
it stops and asks for `migrate`, which recreates that schema.

`pipeline_app` can still delete and change rows, because the pipeline does.

**Setting up.** With compose, fill in the two new passwords in `orchestration/.env`; the
`pipeline-migrate` service does the rest on a new volume. On a volume made earlier, create
the logins once, before starting the rest:

```bash
docker compose -f orchestration/docker-compose.yaml up -d postgres
docker compose -f orchestration/docker-compose.yaml exec postgres \
  bash /docker-entrypoint-initdb.d/20-pipeline-logins.sh
```

On another Postgres, create the two roles as its superuser and grant them `CONNECT` on
the database, then run:

```bash
PIPELINE_ADMIN_DSN=... uv run --extra pipeline python -m pipeline migrate
```

`migrate` refuses (exit 3) while either limited login is a superuser, may create roles or
databases, or belongs to another role, because the grants would then limit nothing. It
exits 1 when a login does not exist yet.

## Not covered

- **No malware scanning.** Type and active-content checks look at magic bytes and a fixed
  set of PDF names. Scripts inside an XFA form (XML in a compressed stream) are not seen. The
  parser never executes anything and runs in a limited child process, but a zero-day in
  the PDF library is not something this page can rule out. On platforms that do not enforce
  `RLIMIT_AS` (macOS generally does not) only the timeout and CPU limit apply.
- **The blocklist is hand-curated and incomplete.** It stops the obvious domains. The
  second layer is the classifier, and the third is a person reading the review page.
- **The classifier is probabilistic.** A confident wrong "safe" is possible, and so is a
  false "unsafe" on a legitimate exam. The 0.6 threshold has not been tuned on real
  data. A false positive costs one source (`--refresh` retries it).
- **The injection patterns are phrases, not understanding.** A paraphrase or another
  language gets through; the schema-constrained classifier output and the human review
  are what bound the damage.
- **The severe lexicon is small** and needs a native-speaker review; one miss means that
  page's text passes through the normal sample path (it is still never stored, since
  the crawler stores no question text).
- **In `full` trace mode the agent's transcript includes the URLs it was shown**, with
  credential values masked but the rest intact, because the trace is how a run is
  debugged. Use `CRAWLER_TRACE_CONTENT=metadata` where that is not acceptable.
- **No live run has happened.** Everything above is verified against synthetic fixtures
  and a replayed web only.
