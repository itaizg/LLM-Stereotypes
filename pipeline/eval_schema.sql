-- The scratch schema evals run in, recreated empty by `pipeline migrate`. Its owner is
-- the owner login, so the eval login can fill and empty it but not drop it.
DROP SCHEMA IF EXISTS crawler_eval CASCADE;
CREATE SCHEMA crawler_eval;
