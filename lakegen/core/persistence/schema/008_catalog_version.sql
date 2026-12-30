-- Monotonic revision used for optimistic concurrency on catalog updates.
ALTER TABLE catalogs
    ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
