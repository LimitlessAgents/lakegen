-- One random id per deployment, used by future telemetry. The table holds
-- exactly one row; the insert is idempotent across restarts.
CREATE TABLE IF NOT EXISTS deployment_meta (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    id UUID NOT NULL DEFAULT gen_random_uuid()
);

INSERT INTO deployment_meta (singleton)
VALUES (TRUE)
ON CONFLICT (singleton) DO NOTHING;
