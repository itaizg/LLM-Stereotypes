# Where the data lives

This repository is public. The exam files belong to their publishers, and the crawler's
recordings are half a million lines of data, so neither belongs in git. They live in one
private S3 bucket, and git holds the hashes that identify them.

| Data | Working copy | In the bucket | In git |
|---|---|---|---|
| Exam files | `.pipeline-data/raw/` | `raw/<sha256>` | the hashes, in `pipeline/ledger.jsonl` |
| Crawler recordings and labels | `crawler/evals/dumps/` | `recordings/raw/<sha256>` | `MANIFEST.json` (hashes), `queries.yaml`, `baseline.json` |
| Crawler run results, E0 predictions | `results/crawler/`, `.pipeline-data/*.json` | `local/...` | nothing |

The Postgres tables stay local. The harness's headline runs stay in `results/`, in git.

## Set up the bucket (once)

1. In the AWS console, create an S3 bucket. Leave **Block all public access** on, and turn
   on **Bucket versioning**: the `local/` files are replaced on each push, and versioning
   keeps the older copies.
2. Create an IAM user for your machine with this policy, and an access key for it:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::BUCKET"},
       {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": "arn:aws:s3:::BUCKET/*"}
     ]
   }
   ```

   `s3:ListBucket` matters: without it S3 answers 403, not 404, for a file that is absent.
3. Add to `.env` (gitignored):

   ```bash
   DATA_BUCKET=s3://BUCKET/llm-stereotypes
   AWS_ACCESS_KEY_ID=...
   AWS_SECRET_ACCESS_KEY=...
   AWS_DEFAULT_REGION=...
   ```

CI has no access to the bucket: tests never use the network (CLAUDE.md), and a key in CI
could be read by code in a pull request. The tests that check the real recordings skip
there and run on a machine that has pulled them.

## Daily use

```bash
uv run --env-file .env python -m pipeline data push   # upload what the bucket lacks
uv run --env-file .env python -m pipeline data pull   # download the recordings
```

- `push` skips content-addressed files that are already there, so it can be stopped and run
  again. `--only exams|recordings|results` uploads one kind.
- With `DATA_BUCKET` set, `pipeline fetch` and `pipeline discover` write each new file to
  the bucket as well as to the local folder.
- After `crawler eval dump`, `label` or `hubs`, push the recordings **before** you commit
  `MANIFEST.json`. Otherwise nobody else can load that commit's recordings.
- Both log every file with its count (`412 of 1087`) and time on stderr, and a line at least
  every 30 seconds, so silence means a hang. A file that fails is logged with the reason and
  the rest go on; after 10 failures the command stops. Run it again to retry.
- `push` fails if the ledger lists an exam file that is neither local nor in the bucket.
- `push` and `pull` refuse recordings that differ from `MANIFEST.json`, so neither can
  overwrite labels that were not saved.
- To restore the exam files on a new machine:
  `aws s3 sync s3://BUCKET/llm-stereotypes/raw .pipeline-data/raw`.

## Why S3 and not Supabase

The exam files alone are about 2.4 GB. Supabase's free plan includes 1 GB of file storage,
and its Pro plan starts at $25 a month (checked 2026-12-25). The pipeline already had an S3
store, which relies on S3 refusing to overwrite an existing file; Supabase's documentation
does not list that condition for uploads.
