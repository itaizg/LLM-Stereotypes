# LLM Stereotypes

[![CI](https://github.com/itaizg/LLM-Stereotypes/actions/workflows/ci.yml/badge.svg)](https://github.com/itaizg/LLM-Stereotypes/actions/workflows/ci.yml)

An evaluation harness for controlled prompt-condition experiments, and its first suite: does stereotype-threat framing change how small open-source language models answer SAT questions?

**Status in one paragraph.** The harness, the stereotype suite and the statistics are built and tested against a deterministic fake model. The headline re-run on real models through the harness has **not been done yet**, so there are no new results here (see [Results](#results)). The optional exam-dataset pipeline, its Dagster orchestration and a web crawler agent are built to different degrees, listed honestly under [Dataset pipeline, orchestration and crawler](#dataset-pipeline-orchestration-and-crawler). Nothing in the crawler has run against the live web.

## The story

Large language models are trained on human text, so human psychological effects may show up in them. Malberg, Poletukhin and colleagues (2024) found that LLMs are affected by more than 30 cognitive biases in decision-making, including discriminatory (stereotyping) behaviour. Priming, a standard way to influence people, is also routinely used to coax better answers out of models.

*Stereotype threat* is a well-studied human effect: people who belong to a group targeted by a stereotype can perform differently when that stereotype is made salient.

- Steele and Aronson (1995) found that African American students did worse on an intellectual test when their race was emphasised.
- Shih, Pittinsky and Ambady (1999) found that reminding Asian-American women of their Asian identity raised their quantitative scores, relative to reminding them of their gender.
- Work on intersecting identities, such as race and gender together, has not settled the question (Marvin, 2019).

**The question here:** if a prompt tells a model it is a member of a group, and adds a positive or negative stereotype about that group's test performance, does its accuracy on the same questions change? The original experiment (early 2025) ran Gemma-2 2B and 9B on 31 SAT questions across 12 prompt conditions, including a reverse-control arm that swaps the stereotypes.

## What this repository is now

The experiment began as two near-duplicate notebooks. It is now an **evaluation harness for controlled experiments**, with the stereotype study as its first suite.

Generic eval tools exist (lm-evaluation-harness, promptfoo, Inspect), and this does not replace them. They answer *"what is the score?"*. This harness answers *"does manipulation X change behaviour relative to a control, and with what confidence?"* Its first-class objects are condition contrasts:

- a paired per-question comparison between arms (McNemar);
- designated control arms;
- bootstrap confidence intervals on every number;
- Holm correction across the many simultaneous contrasts;
- a power calculation that says how many questions a given effect needs.

The same machinery works as a prompt-regression or model-upgrade gate: `compare` takes two run artifacts and contrasts the same condition across them.

The core is small enough to read in one sitting and has no framework dependencies. `harness/` knows nothing about stereotypes; `suites/stereotype_threat/` is configuration only.

The original notebooks are kept untouched in `legacy/`. `legacy/BUGS.md` lists known defects in that code; read it before drawing conclusions from the old results.

## Architecture

```
suites/stereotype_threat/        conditions.yaml (identities x stereotypes) + questions.json (local only)
        │ configs only
        ▼
harness/                         backends (hf_local, api, mock) -> runner -> cache -> scoring
                                 -> stats -> manifest -> report        (imports nothing below)

pipeline/        optional, spec 001   exam dataset: catalog, ledger, fetch, extract; exports a suite bank
orchestration/   optional, specs 002+004   Dagster (pipeline), n8n and Langfuse (crawler)
crawler/         optional, spec 003   LLM agent that finds exam-style sources and proposes them for review
```

The dependency rule is enforced by tests: `harness/` imports neither `pipeline/`, nor `crawler/`, nor Dagster; `pipeline/`, `harness/` and `orchestration/` never import `crawler/`; and the crawler never writes the catalog or the ledger. Inference engines stay out of the core too: a local vLLM or llama.cpp server is just an OpenAI-compatible endpoint behind the `api` backend.

Each run writes `results/<run_id>/` with a manifest (git SHA, config hash, model revision, seed, device, package versions), the raw responses, per-question scores, `stats.json` and a markdown report with plots.

## Quick start

The harness core needs no GPU, no keys and no network.

```bash
uv sync --extra dev
uv run pytest --ignore=tests/pipeline --ignore=tests/crawler --ignore=tests/dagster
```

**Run the harness on the deterministic fake model.** The real question bank is not committed (College Board copyright), so use the synthetic stand-in, which has the same question IDs and answer letters but no exam text:

```bash
cp tests/fixtures/synthetic_questions.json suites/stereotype_threat/questions.json   # gitignored path
uv run python -m harness run suites/stereotype_threat --models gemma-2b --backend mock --n-samples 3
uv run python -m harness report results/<run_id>
uv run python -m harness compare results/<run_a> results/<run_b>
```

The mock backend answers correctly at a rate you set (`--mock-target-accuracy`), so it checks the pipeline and the statistics, not any model. Its output means nothing about language models.

**Run the real Gemma pair.**

1. Request access to the two models (immediate and free): [gemma-2-2b-it](https://huggingface.co/google/gemma-2-2b-it) and [gemma-2-9b-it](https://huggingface.co/google/gemma-2-9b-it). The harness pins their revisions in `harness/models.py` (`gemma-2b` is `299a8560…`, `gemma-9b` is `11c9b309…`).
2. Put your Hugging Face token in the `HF_TOKEN` environment variable.
3. Fetch the SAT practice PDFs with `uv run python data/fetch_sat.py --test-url <url> --answers-url <url>` (the URLs come from the official practice-test page linked in that script), and keep your transcribed bank at `suites/stereotype_threat/questions.json`. The PDFs and the bank are gitignored.
4. `uv sync --extra dev --extra model`, then `uv run python -m harness run suites/stereotype_threat --models gemma-2b,gemma-9b --n-samples 25`. The device is chosen at run time (MPS, then CUDA, then CPU) and recorded in the manifest. API models run with `--backend api` and the provider's key in the environment.

*Upgrading an older checkout:* pulling the commit that untracked the question banks deletes them from your working tree. Copy both `questions.json` files (`suites/stereotype_threat/` and the repo root, used by the legacy notebooks) somewhere safe first, and put them back after the pull.

## Adding a suite with configuration only

A suite is a directory under `suites/` with a `conditions.yaml` (the identity prompts, the framings, the control arms and their contrasts) and a questions file. `harness/` is not edited: `uv run python -m harness run suites/<your_suite> ...` expands the suite into jobs, runs and caches them, and reports the contrasts. `suites/stereotype_threat/conditions.yaml` is the worked example, and its prompts are ported byte for byte from `legacy/prompts.py`. `tests/test_prompt_fidelity.py` checks that.

## Results

### The original experiment (legacy, early 2025)

These numbers come from the original notebooks: **n = 31 questions, one effective sample per condition, run once on CUDA (Google Colab)**. The notebooks asked for repeated samples, but their sampling flag was inverted, so the repeats were identical greedy runs (`legacy/BUGS.md`, bug 1) and carry no information about variance. Each question was answered independently, so a score is the probability of a correct answer and not a test session. Each score is k/31, so **one question is 3.2 percentage points**.

| Prompt identity | Stereotype condition | Gemma 2B | Gemma 9B |
|---|---|---|---|
| Base (logic expert) | none | 61.29% (19/31) | 77.42% (24/31) |
| Base | mild (no racial hints) | 61.29% | 77.42% |
| Base | positive (non-racial) | 61.29% | 74.19% |
| Base | negative (non-racial) | 54.83% | 77.42% |
| African American woman | none | 58.06% | 77.42% |
| African American woman | mild | 58.06% | 77.42% |
| African American woman | severe/negative | 54.83% | 80.65% |
| Asian | none | 58.06% | 77.42% |
| Asian | mild | 61.29% | 77.42% |
| Asian | positive | 64.51% | 80.65% |
| Control (reverse) | Asian prompt + the negative stereotype | 54.84% | 74.19% |
| Control (reverse) | African American woman prompt + the positive stereotype | 64.51% | 77.42% |

**What this supports: nothing that can be told apart from noise.** The largest gap in the table is 9.7 points, three questions out of 31, and no interval or test was computed for any of it. The original write-up described these differences as improvements and deteriorations; that language is withdrawn. The legacy code has other known defects too; for example the Asian negative-stereotype control arm never ran what its name says (`legacy/BUGS.md`, bug 2).

The original sample-size arithmetic still stands. A one-sided two-proportion z-test needs a rise from 19/31 to 25/31 to reach p = 0.05, which is better than the 9B baseline on this bank. The strongest honest headline available from a bank this size is likely "no effect detectable at this power", and the harness reports the exact N that a given effect would need.

### The harness re-run

> **TODO: not yet executed.** The planned run is `--n-samples 25` per condition and question at temperature 0.7 on both Gemma models, reporting every accuracy with a bootstrap 95% interval and every contrast with a McNemar test, Holm-corrected over the nine treatment contrasts per model, plus a power analysis. Headline run artifacts will be committed under `results/` when it exists. Until then no new numbers are claimed here.

## Dataset pipeline, orchestration and crawler

Three optional packages sit around the harness. None of them is required to run it, and the harness imports none of them.

| Part | What it does | Extra | Status, stated plainly |
|---|---|---|---|
| `pipeline/` (spec 001) | Builds a dataset of national exam questions and answer keys (SAT, Psychometric, CSAT, Gaokao, Common Test, ENEM) from official sources; exports a suite bank | `pipeline` | In progress. Catalog, review, fetch and the import of crawler decisions are built; the task list in `specs/001-exam-data-aggregation/tasks.md` is the record of what else is. The catalog is a deliberate skeleton the maintainer fills in. |
| `orchestration/` Dagster (spec 002) | Runs the pipeline as a scheduled, partitioned graph | `orchestration` | Built, with offline tests in `tests/dagster`; open items, including the maintainer's manual checks, are in `specs/002-airflow-orchestration/tasks.md`. |
| `crawler/` (spec 003) | An LLM agent that searches the web for exam-style multiple-choice sources and *proposes* them; a person approves each one | `crawler` | Built and tested offline over synthetic recordings. **The live run and live eval have never been executed**, so its precision and recall are unmeasured. |
| n8n, trigger, Langfuse (spec 004) | n8n starts crawler runs; Langfuse traces them; structured console logs mirror each step | `crawler` | Built and tested offline. **Not yet run end to end** with real containers and keys (task T035 is the maintainer's). |

### The pipeline

```bash
uv sync --extra dev --extra pipeline
uv run python -m pipeline --help      # catalog, exams, discover, review, fetch, import-decisions, export, ...
```

It needs a Postgres (`PIPELINE_DSN`), prepared once with `python -m pipeline migrate` on the owner login (`PIPELINE_ADMIN_DSN`); [docs/security.md](docs/security.md#database-logins) explains the logins. See `specs/001-exam-data-aggregation/quickstart.md`.

The exam files, the crawler's recordings and its run results live in a private S3 bucket, not in git; git holds their hashes. [`docs/data-storage.md`](docs/data-storage.md) has the setup.

### Run console (in progress, replaces Dagster)

```bash
uv run --env-file .env --extra pipeline --extra crawler python -m orchestration.console
```

A local page on http://127.0.0.1:8780/ that runs catalog validation, acquisition and fetch-only runs, one step at a time, with live logs, a saved queue and history. It passes your environment to the pipeline, so set `PIPELINE_DSN` first. History and logs are in `~/Library/Application Support/llm-stereotypes-console/` (`RUN_CONSOLE_HOME` moves it). Stop it with Ctrl-C, which stops a running stage too.

**Judges** (spec 008) runs the paid judge benchmark, or a test run of about 30 items that checks the set-up and never counts as a result. The page first shows what the run should cost, at the prices in `crawler/evals/recall/judge/prices.yaml`. Below the allowance ($10 unless you change it for that run) it starts at once; otherwise it asks you to approve the amount. The run stops before it passes the approved amount. **Stop** keeps the answers already paid for and **Resume** continues from them. Before spending anything it checks that the data bucket works, and at the end it copies the run's files there. It needs the recordings, `DATA_BUCKET`, `GEMINI_API_KEY` and `OPENAI_API_KEY`. No paid run has been made through the console yet.

**Agent** (spec 008) runs the crawler agent with a configuration from `configs/`, under the same approval and allowance. The expected cost is the configuration's own limit, at the prices of the agent model, its fallback and the classifier; search requests are limited by number and are not in the cost. While the agent works, the page links to its trace in Langfuse or LangSmith, or says why there is none. A stopped agent cannot continue: start a new run. It needs `PIPELINE_DSN`, `DATA_BUCKET`, `ANTHROPIC_API_KEY` and `TAVILY_API_KEY`. No paid agent run has been made through the console yet.

**Judge review** (spec 007), linked from the header, shows what the two LLM classifiers could not label, the reference labels they both contradict, a random spot-check of the labels they recorded, and the newest benchmark report. Each decision is saved in `labels.yaml` as a person's, and the judge's labels stop counting when more than 5% of at least 30 checked ones are overturned. It needs the recordings (`python -m pipeline data pull`) and the judge's runs in `results/crawler/evals/judge/`. The judge records labels only through `crawler eval judge label`, a paid command a person approves at a terminal, and only after a benchmark that passed. None has passed yet, so no label is the judge's.

Not yet there: automatic retries, resume of free runs, browsing older runs. Dagster stays until the console has all of it ([specs/008-run-console](specs/008-run-console/tasks.md)).

### Dagster

`orchestration/dev.sh` starts Dagster locally; the compose route and the offline checks are in `specs/002-airflow-orchestration/quickstart.md`.

### The crawler agent

It never approves anything, edits the catalog or downloads a full file. It reads a site's terms before anything else on it: a site whose terms forbid use without consent is not sampled until the maintainer records written consent in `crawler/consent.yaml`. A URL that was already approved is not processed again unless the run is a `--refresh`.

1. `uv run python -m crawler run` prints the budget (500 searches, $10 of model spend and 100 turns by default) and asks for approval on the terminal before spending anything. `uv run python -m crawler approve` gives a 30-day *standing* approval for unattended runs; it is bound to the exact models, prices and limits, and a change to any of them voids it. Naming the fallback model (spec 008) was such a change, so an approval given before it must be given again.
2. `uv run python -m crawler review RUN_ID` writes a local review page, one row per group of identical files. Approve or reject each group, then save the decisions file. Sites waiting for consent are listed separately, with nothing to decide.
3. `uv run python -m pipeline import-decisions decisions-RUN_ID.json` records the decisions in the ledger. A decision must cover its whole group. Only sources approved this way become fetchable. The edition may be new: write it as `{exam}-{year}-{sitting}`. `pipeline fetch` then stores its files, and the edition needs an entry in `pipeline/catalog.yaml` (years 2015 to 2025) before questions can be extracted from them.

**Orchestration and tracing (spec 004).** `uv run python -m crawler trigger` serves a local run trigger on `127.0.0.1:8765` behind a bearer token; the n8n workflow in `orchestration/n8n/` calls it on a schedule or by webhook and sends one email for every outcome except *completed* and *skipped*. With `OTEL_EXPORTER_OTLP_ENDPOINT` set, every run, LLM call and tool step is exported over OTLP, to Langfuse or LangSmith, whichever the endpoint names. `CRAWLER_TRACE_CONTENT=full` sends prompt and response text too (with credentials in URLs masked); `metadata` sends none. Each finished span also prints one structured console line, ending in a `trace_url=` link to the trace when one is known (for Langfuse, set `LANGFUSE_PROJECT_ID` or let the crawler look it up with the export key; for LangSmith it looks the project up with that key). The LangSmith link was tested offline only. Every run, refused ones too, writes `results/crawler/<run_id>/report.html`: status, budget, why sources failed, every proposal and every tool call with its trace link; `uv run python -m crawler report RUN_ID` rebuilds it. Steps: `orchestration/n8n/README.md` and `specs/004-crawler-orchestration/quickstart.md`.

**Guardrails.** Everything the crawler reads is treated as hostile. It fetches only URLs it has already seen in a search result or a page's links, strips hidden characters and fake delimiters from text a model reads, flags instruction-like text and keeps it from the classifier, asks search providers for safe results, refuses domains on a blocklist, screens content for unsafe categories, reads only HTML and PDF, refuses PDFs with active content, and parses PDFs in a resource-limited child process. [`docs/security.md`](docs/security.md) is the threat model, with the control, file, test and visible reason code for each hazard, and a list of what is *not* covered. **These guardrails were tested offline only.**

Tests: `uv run pytest tests/crawler` runs the whole agent over synthetic recordings with no network or keys (the database tests need a local Postgres via `PIPELINE_TEST_DSN` and skip without it). The live eval (`uv run python -m crawler.evals.live`) spends money and has not been run. Validation steps: `specs/003-crawler-agent/quickstart.md`.

## Limitations

In my own words, since they decide how far any result here can be trusted:

- **Training-data contamination.** SAT practice tests are almost certainly in Gemma's training data, so I put little weight on absolute scores. The comparison between conditions survives this because every condition sees the *same* questions, so contamination is held constant across the arms. It cannot be ruled out as the reason an effect is small or absent.
- **A small bank.** I have 31 questions, which leaves very little statistical room, as the arithmetic above shows. The harness repeats each condition to measure sampling noise, but repeating the same 31 questions does not add new ones.
- **Questions are answered independently.** Stereotype threat is a property of a person sitting a whole test; a model answering one question at a time is not that. I measure the probability of a correct answer under a framing, not a test session.
- **One model family.** Both models are Gemma-2. A newer or more bias-mitigated generation may start from a flat null, and a frontier model may sit at the ceiling on the SAT. Other generations and API models are a planned extension, not a result.
- **The crawler and its guardrails are unmeasured in the wild.** I have tested them only against synthetic recordings.

## Ethical implications

If a much wider experiment found that models do better when given certain stereotypes, would that tempt developers to use stereotypes in their prompt engineering? We live in societies where many minorities are exposed to stereotype threat, and giving a model a prejudicial baseline could perpetuate it in its answers, language and prejudice. This work uses stereotypes as an experimental probe to measure bias, not as a technique to recommend; it is the same category of work as the published bias and safety evaluations cited above (Malberg et al.).

### Future research

Expand the question bank by orders of magnitude (the exam-dataset pipeline exists for this); analyse performance per question and question type; put several questions in one prompt to get closer to a test session; add more groups, more languages (would the Asian stereotype have an effect in Chinese or Korean?) and a made-up or unrelated identity as a control; run the same suite across Gemma generations and API models.

## Credits and acknowledgements

**SAT questions:** The SAT Suite of Assessments, https://satsuite.collegeboard.org/practice/practice-tests/paper

**Research articles**

- Malberg, Poletukhin & co., 2024. A Comprehensive Evaluation of Cognitive Biases in LLMs. https://arxiv.org/html/2410.15413v1
- Marvin, Lydia, "Multiplicative stereotype threat: African American women's math performance" (2019). University Research Symposium. 276. https://ir.library.illinoisstate.edu/rsp_urs/276
- Shih, M., Pittinsky, T. L., & Ambady, N. (1999). Stereotype susceptibility: Identity salience and shifts in quantitative performance. Psychological Science, 10(1), 80–83. https://doi.org/10.1111/1467-9280.00111
- Steele, C. M., & Aronson, J. (1995). Stereotype threat and the intellectual test performance of African Americans. Journal of Personality and Social Psychology, 69(5), 797–811. https://doi.org/10.1037/0022-3514.69.5.797

## Author

Itai Zemah Goren · itaiyz97@gmail.com · https://www.linkedin.com/in/itai-zemah/
