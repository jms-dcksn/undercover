-- Repeatable Postgres-only upgrade; portable tables are defined in tables.py.
ALTER TABLE undercover.runs DROP CONSTRAINT IF EXISTS runs_state_check;
ALTER TABLE undercover.runs ADD CONSTRAINT runs_state_check
    CHECK (state IN ('running', 'paused', 'completed', 'failed'));
DROP INDEX IF EXISTS undercover.one_active_run;
CREATE UNIQUE INDEX one_active_run ON undercover.runs (claim_id)
    WHERE state IN ('running', 'paused');

DO $$
DECLARE
    app_table RECORD;
BEGIN
    FOR app_table IN SELECT tablename FROM pg_tables WHERE schemaname = 'undercover' LOOP
        EXECUTE format('ALTER TABLE undercover.%I ENABLE ROW LEVEL SECURITY', app_table.tablename);
    END LOOP;
END $$;
