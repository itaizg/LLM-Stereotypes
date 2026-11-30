-- Brings a schema version 4 store to version 5 (spec 003 FR-023b).
--
-- `pipeline fetch` records the full file's SHA-256 on the members of an approved
-- crawler content group whose full files turned out to differ, which splits the group
-- for a new review. store.apply_schema runs this file in one transaction, after
-- schema.sql. Every statement is idempotent.

ALTER TABLE crawler_proposals ADD COLUMN IF NOT EXISTS full_file_sha256 text;

INSERT INTO schema_version (id, version) VALUES (true, 5)
    ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version;
