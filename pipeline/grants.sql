-- What each login may do (pipeline/access.py). Run by `pipeline migrate` as the owner.
-- Everything is revoked first, so this file is the whole of what they hold.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM pipeline_app, pipeline_eval;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, pipeline_app, pipeline_eval;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, pipeline_app, pipeline_eval;
GRANT USAGE ON SCHEMA public TO pipeline_app, pipeline_eval;

-- No temporary tables: one named like a real table hides it for the rest of the session,
-- so an eval could stop sharing its request times. PUBLIC holds this right by default.
DO $$ BEGIN
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC, pipeline_app, pipeline_eval',
                   current_database());
END $$;

-- Normal runs: rows, never tables.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pipeline_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pipeline_app;
REVOKE INSERT, UPDATE, DELETE ON schema_version FROM pipeline_app;

-- Evals: the scratch schema, plus the request times shared with real runs, so that an
-- eval and a run never hit the same site too close together.
GRANT USAGE, CREATE ON SCHEMA crawler_eval TO pipeline_eval;
GRANT SELECT, INSERT, UPDATE ON host_requests TO pipeline_eval;
