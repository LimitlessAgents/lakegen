-- Prompts shape the whole session, so they live on the session row. Inference
-- settings can change mid-session, so they live on the turn that used them.
-- The session copy is the fallback for a session that has no turn yet.
-- NULL in `sessions` means "use the current default" (built-in prompt or env
-- inference setting); NULL in `agent_turns` means the turn ran before these
-- columns existed.
ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS system_prompt TEXT,
    ADD COLUMN IF NOT EXISTS compression_prompt TEXT,
    ADD COLUMN IF NOT EXISTS compression_model TEXT,
    ADD COLUMN IF NOT EXISTS model TEXT,
    ADD COLUMN IF NOT EXISTS provider TEXT,
    ADD COLUMN IF NOT EXISTS context_window INTEGER;

ALTER TABLE agent_turns
    ADD COLUMN IF NOT EXISTS model TEXT,
    ADD COLUMN IF NOT EXISTS provider TEXT,
    ADD COLUMN IF NOT EXISTS context_window INTEGER;
