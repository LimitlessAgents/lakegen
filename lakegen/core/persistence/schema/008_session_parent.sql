-- Parent link for subagent sessions. Deletion is recursive in the repository;
-- the default restrictive foreign key prevents accidentally orphaning children.
ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS parent_id UUID REFERENCES sessions(id);

CREATE INDEX IF NOT EXISTS sessions_parent_id_idx
    ON sessions (parent_id);
